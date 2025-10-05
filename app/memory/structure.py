from __future__ import annotations
import os, re, json
from functools import lru_cache
from django.conf import settings
from pydantic import BaseModel, Field, ValidationError
from langchain.text_splitter import RecursiveCharacterTextSplitter
from langchain_openai import ChatOpenAI
from typing import Dict, Tuple, List, Optional
from core.selectors import get_llm_config
from engine.selectors import get_retrieve_config

# -----------------------------
# Config (RetrieveConfig with env fallbacks)
# -----------------------------
def _structure_config() -> Dict[str, object]:
    _rcfg = get_retrieve_config()
    use_llm = (
        getattr(_rcfg, "structure_use_llm", None)
        or getattr(settings, "STRUCTURE_USE_LLM", True)
    )

    max_sections = int(
        getattr(_rcfg, "structure_max_sections", None)
        or getattr(settings, "STRUCTURE_MAX_SECTIONS", 500)
    )

    windows_csv = (
        getattr(_rcfg, "structure_windows_csv", None)
        or getattr(settings, "STRUCTURE_WINDOWS", "8000,6000,4000")
    )

    windows: Tuple[int, ...] = tuple(
        int(x)
        for x in str(windows_csv).replace(" ", "").split(",")
        if x.strip().isdigit()
    ) or (8000, 6000, 4000)

    return {
        "STRUCTURE_USE_LLM": use_llm,
        "STRUCTURE_MAX_SECTIONS": max_sections,
        "STRUCTURE_WINDOWS": windows,
    }

# -----------------------------
# Models
# -----------------------------
class Section(BaseModel):
    title: str = Field(min_length=1)
    start: int = Field(ge=0)
    end: int   = Field(ge=0)
    level: int = Field(default=1, ge=1, le=6)

class Outline(BaseModel):
    title: Optional[str] = None
    sections: List[Section] = Field(default_factory=list)

# -----------------------------
# Prompt
# -----------------------------
PROMPT = """You are given RAW TEXT from a document. Return a strict JSON object
that outlines sections by 0-based character offsets (end-exclusive).
No invention. If no headings, return a single section covering all text.
Return ONLY JSON.

JSON SCHEMA:
{schema}

RAW TEXT (may be truncated):
{chunk}
"""

# -----------------------------
# Regex utilities
# -----------------------------
_WS_RE = re.compile(r"[ \t]+")
_NL_RE = re.compile(r"\n{3,}")
_HEADING_RE = re.compile(
    r"^(?:#{1,6}\s+.*|(?:\d+\.)+\s+.+|[A-Z][A-Z0-9 _\-]{3,}$)",
    re.MULTILINE,
)

def _normalize(s: str) -> str:
    s = (s or "").replace("\r\n", "\n").replace("\r", "\n")
    s = _WS_RE.sub(" ", s)
    s = _NL_RE.sub("\n\n", s)
    return s.strip()

@lru_cache(maxsize=1)
def _llm() -> ChatOpenAI:
    cfg = get_llm_config()
    model_name = (cfg.text_model if cfg else os.getenv("OPENAI_MODEL", "gpt-4o-mini"))
    return ChatOpenAI(model=model_name)

def _json_from_any(s: str) -> dict | None:
    s = (s or "").strip()
    if not s:
        return None
    try:
        return json.loads(s)
    except Exception:
        pass
    # Try last {...} block at end
    m = re.search(r"\{.*\}\s*$", s, re.DOTALL)
    if m:
        try:
            return json.loads(m.group(0))
        except Exception:
            return None
    return None

def _heuristic_outline(text: str, doc_title: str) -> List[Section]:
    
    cfg = _structure_config()
    STRUCTURE_MAX_SECTIONS = cfg["STRUCTURE_MAX_SECTIONS"]
    
    n = len(text)
    if n == 0:
        return []
    hits = [m.start() for m in _HEADING_RE.finditer(text)]
    if not hits:
        return [Section(title=(doc_title or "Document"), start=0, end=n, level=1)]
    if hits[0] != 0:
        hits = [0] + hits
    out: List[Section] = []
    for i, st in enumerate(hits):
        en = hits[i + 1] if i + 1 < len(hits) else n
        chunk = text[st:en].strip()
        if not chunk:
            continue
        first = (chunk.split("\n", 1)[0].lstrip("# ").strip()) or doc_title or "Section"
        out.append(Section(title=first, start=st, end=en, level=1))
        if len(out) >= STRUCTURE_MAX_SECTIONS:
            break
    return out

def _try_outline_llm(window_text: str, doc_title: str) -> Optional[Outline]:
    
    cfg = _structure_config()
    STRUCTURE_MAX_SECTIONS = cfg["STRUCTURE_MAX_SECTIONS"]

    schema = Outline.model_json_schema()
    msg = PROMPT.format(schema=json.dumps(schema, ensure_ascii=False), chunk=window_text[:10000])
    try:
        resp = _llm().invoke([{"role": "user", "content": msg}]).content or ""
    except Exception:
        return None

    data = _json_from_any(resp)
    if not data:
        return None

    try:
        o = Outline.model_validate(data)
    except ValidationError:
        return None

    n = len(window_text)
    cl: List[Section] = []
    for s in o.sections[:STRUCTURE_MAX_SECTIONS]:
        st = max(0, min(int(s.start), n))
        en = max(st, min(int(s.end), n))
        lvl = max(1, min(6, int(s.level or 1)))
        title = (s.title or doc_title or "Section").strip()
        if en > st and title:
            cl.append(Section(title=title, start=st, end=en, level=lvl))
    if not cl:
        cl = [Section(title=(doc_title or "Document"), start=0, end=n, level=1)]
    return Outline(title=(o.title or doc_title), sections=cl)

# ---------- Public API ----------
def build_chunks(raw: str, doc_title: str, max_len: int = 300, overlap: int = 120) -> list[dict]:
    
    cfg = _structure_config()
    STRUCTURE_USE_LLM = cfg["STRUCTURE_USE_LLM"]
    STRUCTURE_WINDOWS = cfg["STRUCTURE_WINDOWS"]
    STRUCTURE_MAX_SECTIONS = cfg["STRUCTURE_MAX_SECTIONS"]

    assert max_len > 200, "max_len should be > 200"
    overlap = max(0, min(overlap, max_len // 3))
    raw = _normalize(raw)
    if not raw:
        return []

    # 1) Sectioning (LLM or heuristic)
    sections: List[Section] = []
    if STRUCTURE_USE_LLM:
        for win in STRUCTURE_WINDOWS:
            acc: List[Section] = []
            ok = True
            for i in range(0, len(raw), win):
                o = _try_outline_llm(raw[i : i + win], doc_title=doc_title)
                if not o:
                    ok = False
                    break
                for s in o.sections:
                    acc.append(
                        Section(
                            title=s.title,
                            start=s.start + i,
                            end=s.end + i,
                            level=s.level,
                        )
                    )
                if len(acc) >= STRUCTURE_MAX_SECTIONS:
                    acc = acc[:STRUCTURE_MAX_SECTIONS]
                    break
            if ok and acc:
                sections = acc
                break

    if not sections:
        sections = _heuristic_outline(raw, doc_title)

    # 2) Chunking
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=max_len,
        chunk_overlap=overlap,
        separators=["\n\n", "\n", ". ", " ", ""],
    )

    out: list[dict] = []
    hard_cap = STRUCTURE_MAX_SECTIONS * 10  # keep a sane upper bound
    for s in sections:
        span = raw[s.start : s.end].strip()
        if not span:
            continue
        parts = [p.strip() for p in splitter.split_text(span) if p.strip()]
        for p in parts:
            piece = p if len(p) <= max_len else p[:max_len]
            out.append(
                {
                    "title": doc_title,
                    "content": piece,
                }
            )
            if len(out) >= hard_cap:
                break
        if len(out) >= hard_cap:
            break
    return out
