from __future__ import annotations

import os, html, logging, math, time, asyncio, re, json
from typing import Any, Dict, List, Optional, Tuple

import requests
import httpx
from asgiref.sync import sync_to_async
from langchain_core.tools import tool
from pydantic import BaseModel, Field, field_validator
import wikipedia
from wikipedia.exceptions import PageError, DisambiguationError
from django.core.exceptions import ObjectDoesNotExist
from urllib.parse import quote_plus

logger = logging.getLogger(__name__)

# ==========================================================
# Settings / utils
# ==========================================================
class _S:
    # timeouts (seconds)
    rpc_timeout_s = 20
    # retries
    retry_attempts = 3
    retry_base_delay_s = 0.25
    retry_max_delay_s = 2.0
    # limits
    max_msg_len = 4000
    # service/provider enums
    services = {"whatsapp", "messenger", "instagram", "telegram"}
    providers = {"google", "microsoft", "apple_ics"}

class _W:
    # Web tools
    default_user_agent = "InvatexBot/1.0"
    search_provider = os.getenv("WEB_SEARCH_PROVIDER", "ddg")  # 'ddg' or 'serpapi'
    serpapi_key = os.getenv("SERPAPI_API_KEY")
    search_results = 5
    fetch_timeout_s = 12
    fetch_max_bytes = 700_000
    extract_max_chars = 2500

def _elapsed_ms(t0: float) -> float:
    return (time.monotonic() - t0) * 1000.0

def _preview_val(v: Any, n: int = 160) -> str:
    try:
        s = str(v)
    except Exception:
        s = repr(v)
    return s if len(s) <= n else f"{s[: n//2]} … {s[-(n//2):]}"

def _wrap_succeeded(data: Any, **meta) -> Dict[str, Any]:
    return {"status": "succeeded", "data": data, "meta": meta or {}}

def _wrap_failed(err: str, **meta) -> Dict[str, Any]:
    return {"status": "failed", "error": err, "meta": meta or {}}

async def _with_timeout(coro, timeout: float, label: str):
    try:
        return await asyncio.wait_for(coro, timeout=timeout)
    except asyncio.TimeoutError:
        raise RuntimeError(f"{label} timeout after {timeout}s")

async def _retry_async(
    label: str,
    fn,
    *args,
    attempts: int = _S.retry_attempts,
    retry_on: Tuple[type, ...] = (Exception,),
    **kwargs,
):
    """Retry only on given exception types (prevents noisy logs on expected errors)."""
    delay = _S.retry_base_delay_s
    for i in range(1, attempts + 1):
        try:
            return await fn(*args, **kwargs)
        except Exception as e:
            if not isinstance(e, retry_on) or i >= attempts:
                if isinstance(e, retry_on):
                    logger.exception("[%s] failed after %d attempts", label, i)
                raise
            logger.warning("[%s] attempt %d failed: %s — retrying in %.2fs", label, i, e, delay)
            await asyncio.sleep(delay)
            delay = min(_S.retry_max_delay_s, delay * 2)

def _pass_through_if_status_dict(obj: Any, fallback_data_meta: Dict[str, Any]) -> Dict[str, Any]:
    if isinstance(obj, dict) and "status" in obj:
        return obj
    return _wrap_succeeded(obj, **fallback_data_meta)

# ==========================================================
# Structured arg schemas (Pydantic)
# ==========================================================
class WikipediaInput(BaseModel):
    query: str = Field(..., description="Topic to summarize in 1–2 sentences")

class CalcInput(BaseModel):
    expression: str = Field(..., description="Math expression, e.g., '2*(3+4) - sqrt(9)'")

# Web tools schemas
class WebSearchInput(BaseModel):
    query: str = Field(..., min_length=2, description="Web query to search")
    max_results: int = Field(_W.search_results, ge=1, le=10, description="How many results to return")

class WebFetchInput(BaseModel):
    url: str = Field(..., description="URL to fetch and extract a readable summary from")
    max_chars: int = Field(_W.extract_max_chars, ge=400, le=10000, description="Max chars of extracted content")

# ==========================================================
# Small HTML helpers for web_fetch
# ==========================================================
def _strip_tags(html_text: str) -> str:
    text = re.sub(r"(?is)<script.*?>.*?</script>", " ", html_text)
    text = re.sub(r"(?is)<style.*?>.*?</style>", " ", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n{2,}", "\n", text)
    return text.strip()

def _extract_readable(html_text: str) -> str:
    lowered = html_text.lower()
    for tag in ("<article", "<main", "<body"):
        idx = lowered.find(tag)
        if idx != -1:
            chunk = html_text[idx: idx + 350_000]
            return _strip_tags(chunk)
    return _strip_tags(html_text)

async def _http_get(url: str, timeout: float) -> Tuple[int, str, str]:
    headers = {"User-Agent": _W.default_user_agent, "Accept": "text/html,application/xhtml+xml"}
    if httpx:
        async with httpx.AsyncClient(follow_redirects=True, headers=headers, timeout=timeout) as client:
            r = await client.get(url)
            text = r.text if len(r.content) <= _W.fetch_max_bytes else r.content[:_W.fetch_max_bytes].decode(errors="ignore")
            return r.status_code, r.headers.get("content-type", ""), text
    # fallback sync via thread (requests)
    def _sync_get():
        r = requests.get(url, headers=headers, timeout=timeout, allow_redirects=True)
        content = r.content[:_W.fetch_max_bytes]
        try:
            text = content.decode(r.apparent_encoding or "utf-8", errors="ignore")
        except Exception:
            text = content.decode("utf-8", errors="ignore")
        return r.status_code, r.headers.get("content-type", ""), text
    return await sync_to_async(_sync_get)()

# ==========================================================
# Tools
# ==========================================================
@tool("search_wikipedia", args_schema=WikipediaInput)
async def search_wikipedia(query: str) -> Dict[str, Any]:
    """
    Return a brief 1–2 sentence summary for a topic from Wikipedia.
    - Quiet for expected failures (no stack traces)
    - Does a search first and returns suggestions if nothing matches
    """
    t0 = time.monotonic()
    q = (query or "").strip()
    logger.info("[tool:wikipedia] start query=%s", _preview_val(q))
    if not q:
        return _wrap_failed("Empty query")

    try:
        # 1) search first (no retry needed)
        hits = await _with_timeout(sync_to_async(wikipedia.search), _S.rpc_timeout_s, "wikipedia.search")(q, results=5)
        if not hits:
            logger.info("[tool:wikipedia] no results for %r", q)
            return _wrap_failed("No results found on Wikipedia", query=q)

        # Prefer exact/starts-with match, else top result
        title = next((h for h in hits if h.lower() == q.lower() or h.lower().startswith(q.lower())), hits[0])

        # 2) fetch summary; retry only on generic network-ish errors
        summary = await _with_timeout(
            _retry_async("wikipedia.summary", sync_to_async(wikipedia.summary), title, sentences=2,
                         retry_on=(RuntimeError, ConnectionError, TimeoutError, Exception)),
            _S.rpc_timeout_s,
            "wikipedia.summary",
        )

        elapsed = _elapsed_ms(t0)
        logger.info("[tool:wikipedia] ok title=%s len=%d in %.1fms", title, len(summary or ""), elapsed)
        return _wrap_succeeded({"query": q, "title": title, "summary": summary}, elapsed_ms=elapsed, suggestions=hits)
    except DisambiguationError as e:
        opts = e.options[:8]
        logger.info("[tool:wikipedia] disambiguation query=%r opts=%s", q, opts)
        return _wrap_failed(f"Ambiguous query. Try one of: {', '.join(opts[:5])}", suggestions=opts, query=q)
    except PageError:
        # Expected “not found” → no traceback
        logger.info("[tool:wikipedia] page not found for %r", q)
        return _wrap_failed("No Wikipedia page found.", query=q)
    except Exception as e:
        logger.exception("[tool:wikipedia] unexpected error query=%r", q)
        return _wrap_failed(f"Wikipedia Error: {e}", query=q)

@tool("calculate_math_expression", args_schema=CalcInput)
async def calculate_math_expression(expression: str) -> Dict[str, Any]:
    """Safely evaluate a basic math expression like '2*(3+4) - sqrt(9)'."""
    t0 = time.monotonic()
    logger.info("[tool:calc] start expr=%s", _preview_val(expression))
    try:
        res = await _with_timeout(
            sync_to_async(eval, thread_sensitive=True)(expression, {"__builtins__": {}}, {"sqrt": math.sqrt}),
            _S.rpc_timeout_s,
            "calc.eval",
        )
        elapsed = _elapsed_ms(t0)
        logger.info("[tool:calc] ok result=%s in %.1fms", _preview_val(res), elapsed)
        return _wrap_succeeded({"expression": expression, "result": res}, elapsed_ms=elapsed)
    except Exception as e:
        logger.exception("[tool:calc] error expr=%r", expression)
        return _wrap_failed(f"Math Error: {e}")

# ---------- Web tools ----------
async def _search_ddg(q: str, n: int) -> List[Dict[str, str]]:
    url = "https://html.duckduckgo.com/html/?q=" + quote_plus(q)
    status, ctype, body = await _http_get(url, timeout=_W.fetch_timeout_s)
    if status != 200:
        return []
    links = re.findall(r'<a[^>]+class="[^"]*result__a[^"]*"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', body, flags=re.I|re.S)
    out = []
    for href, title_html in links:
        if not href.startswith("http"):
            continue
        title = _strip_tags(title_html)[:180]
        out.append({"title": title, "url": href, "snippet": ""})
        if len(out) >= n:
            break
    return out

async def _search_serpapi(q: str, n: int) -> List[Dict[str, str]]:
    if not _W.serpapi_key:
        return []
    api = f"https://serpapi.com/search.json?engine=google&q={quote_plus(q)}&num={n}&hl=en&api_key={_W.serpapi_key}"
    status, ctype, body = await _http_get(api, timeout=_W.fetch_timeout_s)
    if status != 200:
        return []
    try:
        data = json.loads(body)
    except Exception:
        return []
    out = []
    for item in (data.get("organic_results") or [])[:n]:
        out.append({
            "title": (item.get("title") or "")[:180],
            "url": item.get("link") or "",
            "snippet": (item.get("snippet") or "")[:220],
        })
    return [r for r in out if r["url"]]

@tool("web_search", args_schema=WebSearchInput)
async def web_search(query: str, max_results: int = _W.search_results) -> Dict[str, Any]:
    """Search the web and return top results (title, url, snippet)."""
    t0 = time.monotonic()
    q = re.sub(r"\s+", " ", (query or "").strip())
    if len(q) < 2:
        return _wrap_failed("Query too short")
    try:
        if _W.search_provider == "serpapi" and _W.serpapi_key:
            results = await _search_serpapi(q, max_results)
        else:
            results = await _search_ddg(q, max_results)
        elapsed = _elapsed_ms(t0)
        if not results:
            return _wrap_failed("No results", query=q, elapsed_ms=elapsed)
        return _wrap_succeeded({"query": q, "results": results}, elapsed_ms=elapsed)
    except Exception as e:
        logger.exception("[tool:web_search] error q=%r", q)
        return _wrap_failed(f"Search Error: {e}", query=q)

@tool("web_fetch", args_schema=WebFetchInput)
async def web_fetch(url: str, max_chars: int = _W.extract_max_chars) -> Dict[str, Any]:
    """Fetch a URL and return a compact, readable text extract plus metadata."""
    t0 = time.monotonic()
    u = (url or "").strip()
    if not (u.startswith("http://") or u.startswith("https://")):
        return _wrap_failed("URL must start with http:// or https://", url=u)
    try:
        status, ctype, body = await _http_get(u, timeout=_W.fetch_timeout_s)
        if status != 200:
            return _wrap_failed(f"HTTP {status}", url=u)
        if "html" not in (ctype or "").lower():
            preview = body[: max_chars]
            elapsed = _elapsed_ms(t0)
            return _wrap_succeeded({"url": u, "content_type": ctype or "", "text": preview}, elapsed_ms=elapsed)
        text = _extract_readable(body)[: max_chars]
        elapsed = _elapsed_ms(t0)
        return _wrap_succeeded({"url": u, "content_type": ctype or "", "text": text}, elapsed_ms=elapsed)
    except Exception as e:
        logger.exception("[tool:web_fetch] error url=%r", u)
        return _wrap_failed(f"Fetch Error: {e}", url=u)

# ==========================================================
# Canonical registry (tools exposed to the agent)
# ==========================================================
AGENT_TOOLS: Dict[str, Any] = {
    "search_wikipedia": search_wikipedia,
    "calculate_math_expression": calculate_math_expression,
    "web_search": web_search,
    "web_fetch": web_fetch,
}
