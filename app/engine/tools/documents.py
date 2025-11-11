# app/memory/tools/documents.py
from __future__ import annotations

import os
import logging
from typing import Any, Dict, List, Optional

from langchain_core.tools import tool
from pydantic import BaseModel, Field
from langchain_core.messages import HumanMessage, SystemMessage

from memory.models import _strip_ctrl

from .utils import (
    MAX_EXTRACTED_CHARS_PER_DOC,
    TOKENS_PER_DOC_DEFAULT,
    MAX_SOURCES_PER_ANALYSIS,
    get_tool_context,
    _db_list_docs,
    _rank_docs,
    _doc_content_snippet,
    _compact_meta_summary,
    _pretty_meta_for_llm,
    _llm,
)

log = logging.getLogger(__name__)

# --------------------------------------------------------------------------------------
# Input Schemas (documents)
# --------------------------------------------------------------------------------------
class DocumentsListInput(BaseModel):
    query: Optional[str] = Field(None, description="Filter by title/file name (fuzzy).")
    limit: int = Field(20, ge=1, le=200, description="Max number of documents to list (per visitor)")

class DocumentsFetchInput(BaseModel):
    query: str = Field(..., description="Title/file-name/keywords to fetch the closest document(s)")
    limit: int = Field(1, ge=1, le=5, description="How many docs to return")
    include_content: bool = Field(True, description="Include truncated content (already extracted)")
    sample_chars_per_doc: int = Field(MAX_EXTRACTED_CHARS_PER_DOC, ge=1000, le=100000, description="Character cap per doc")
    tokens_per_doc: int = Field(TOKENS_PER_DOC_DEFAULT, ge=2000, le=14000, description="Token cap per doc")

class DocumentsAnalyzeInput(BaseModel):
    question: str = Field(..., description="Your question about the documents")
    search_query: Optional[str] = Field(None, description="Name/title filter; leave empty to analyze recent files in visitor")
    limit_files: int = Field(3, ge=1, le=MAX_SOURCES_PER_ANALYSIS, description="How many files to analyze")
    sample_chars_per_doc: int = Field(MAX_EXTRACTED_CHARS_PER_DOC, ge=2000, le=100000, description="Content char cap per doc")
    tokens_per_doc: int = Field(TOKENS_PER_DOC_DEFAULT, ge=2000, le=14000, description="Token cap per doc")
    make_slides: bool = Field(False, description="If true, also generate slides grounded on these sources")
    slides_max_sections: int = Field(6, ge=3, le=16, description="Max sections when creating slides")

class DocumentsSlidesInput(BaseModel):
    query: str = Field(..., description="Title/file-name/keywords to find doc(s) to turn into slides")
    limit_files: int = Field(3, ge=1, le=MAX_SOURCES_PER_ANALYSIS, description="Max docs to pull into slides")
    sample_chars_per_doc: int = Field(MAX_EXTRACTED_CHARS_PER_DOC, ge=2000, le=100000, description="Content char cap per doc")
    tokens_per_doc: int = Field(TOKENS_PER_DOC_DEFAULT, ge=2000, le=14000, description="Token cap per doc")
    slides_max_sections: int = Field(6, ge=3, le=16, description="Max sections in the deck")
    title_override: Optional[str] = Field(None, description="Optional deck title to force")

# --------------------------------------------------------------------------------------
# Helper for analyzer (inject meta into LLM context)
# --------------------------------------------------------------------------------------
async def _llm_analyze_sources(
    *, question: str, sources: List[Dict[str, Any]], model: Optional[str] = None
) -> Dict[str, Any]:
    """
    sources item: {title, file_name, updated_at, meta, content}
    We inject BOTH content and compact meta JSON for each source into the LLM prompt.
    """
    llm = _llm(model=model, temperature=0.2)
    sys = (
        "You are a precise analyst. Use ONLY the provided sources.\n"
        "Return STRICT JSON: "
        '{"answer":"...","bullets":["..."],"citations":[{"title":"...","meta":{}}]}'
    )

    src_lines: List[str] = []
    for i, s in enumerate(sources, 1):
        title = _strip_ctrl(s.get("title") or s.get("file_name") or f"Source {i}")
        meta_json = _pretty_meta_for_llm(s.get("meta"), max_len=1600)
        snippet = _strip_ctrl((s.get("content") or "")[:4000])
        src_lines.append(f"[{i}] {title}\nMETA: {meta_json}\nCONTENT:\n{snippet}\n")

    user = (
        "SOURCES:\n\n" + "\n".join(src_lines) +
        f"\nQUESTION:\n{_strip_ctrl(question.strip())}\n"
    )

    try:
        msg = await llm.ainvoke([SystemMessage(content=sys), HumanMessage(content=user[:14000])])
        raw = (getattr(msg, "content", "") or "").strip()
        import json as _json
        data = _json.loads(raw if raw.startswith("{") else raw[raw.find("{"):raw.rfind("}") + 1])
        # sanitize
        data["answer"] = _strip_ctrl((data.get("answer") or "").strip())
        data["bullets"] = [_strip_ctrl(b) for b in (data.get("bullets") or []) if isinstance(b, str) and b.strip()]
        cits = data.get("citations") or []
        new_cits = []
        for c in cits:
            title = _strip_ctrl((c or {}).get("title") or "")
            meta = c.get("meta") if isinstance(c.get("meta"), dict) else {}
            new_cits.append({"title": title, "meta": meta})
        data["citations"] = new_cits
        return data
    except Exception:
        return {"answer": "I don't have enough information in the provided sources.", "bullets": [], "citations": []}

# --------------------------------------------------------------------------------------
# Tools (VISITOR-SCOPED)
# --------------------------------------------------------------------------------------
@tool(
    "documents_list",
    args_schema=DocumentsListInput,
    description="List visitor documents. Returns title, file_name, updated_at, and meta (visitor-scoped).",
)
async def documents_list(query: Optional[str] = None, limit: int = 20) -> Dict[str, Any]:
    ctx = get_tool_context()
    visitor_id = ctx.get("visitor_id")
    if not visitor_id:
        return {"status": "failed", "summary": "Missing visitor context.", "data": {}}

    items = await _db_list_docs(visitor_id=int(visitor_id), query=(query or "").strip(), limit=limit)
    ranked = _rank_docs(items, query) if query else items

    assets = []
    for d in ranked[:limit]:
        assets.append(
            {
                "title": (d.title or os.path.basename(d.file.name)),
                "file_name": os.path.basename(d.file.name),
                "updated_at": d.updated_at.isoformat(),
                "index_status": d.index_status,
                "sha256": d.sha256,
                "meta": d.meta or {},
            }
        )

    if not assets:
        return {"status": "not_found", "summary": "No documents in this visitor.", "data": {"assets": []}}

    # Caller-LLM friendly summary (include compact meta bits)
    parts = []
    for a in assets[:5]:
        parts.append(f"{a['title']} ({_compact_meta_summary(a.get('meta'))})")
    summary_out = f"Found {len(assets)} document(s): " + "; ".join(parts) + "."
    return {"status": "ok", "summary": summary_out, "data": {"assets": assets}}

@tool(
    "documents_fetch",
    args_schema=DocumentsFetchInput,
    description="Fetch closest visitor document(s) by fuzzy title/file/keywords; optionally include content.",
)
async def documents_fetch(
    query: str,
    limit: int = 1,
    include_content: bool = True,
    sample_chars_per_doc: int = MAX_EXTRACTED_CHARS_PER_DOC,
    tokens_per_doc: int = TOKENS_PER_DOC_DEFAULT,
) -> Dict[str, Any]:
    ctx = get_tool_context()
    visitor_id = ctx.get("visitor_id")
    if not visitor_id:
        return {"status": "failed", "summary": "Missing visitor context.", "data": {}}

    items = await _db_list_docs(visitor_id=int(visitor_id), query=(query or "").strip(), limit=200)
    if not items:
        return {"status": "not_found", "summary": f"No documents found for “{query}”.", "data": {}}

    ranked = _rank_docs(items, query)[:limit]
    assets = []
    for d in ranked:
        payload = {
            "title": (d.title or os.path.basename(d.file.name)),
            "file_name": os.path.basename(d.file.name),
            "updated_at": d.updated_at.isoformat(),
            "index_status": d.index_status,
            "sha256": d.sha256,
            "meta": d.meta or {},
        }
        if include_content:
            payload["content"] = _doc_content_snippet(
                d, limit_chars=sample_chars_per_doc, token_cap=tokens_per_doc
            )
        assets.append(payload)

    # Include meta in the summary for the caller LLM
    parts = []
    for a in assets:
        parts.append(f"{a['title']} ({_compact_meta_summary(a.get('meta'))})")
    summary_out = f"Fetched {len(assets)} document(s): " + "; ".join(parts) + "."
    return {"status": "ok", "summary": summary_out, "data": {"assets": assets}}

@tool(
    "documents_analyze",
    args_schema=DocumentsAnalyzeInput,
    description=("Answer a question using visitor documents. Returns analysis + sources. "
                 "Set make_slides=true to also generate slides grounded on these sources."),
)
async def documents_analyze(
    question: str,
    search_query: Optional[str] = None,
    limit_files: int = 3,
    sample_chars_per_doc: int = MAX_EXTRACTED_CHARS_PER_DOC,
    tokens_per_doc: int = TOKENS_PER_DOC_DEFAULT,
    slides_max_sections: int = 6,
) -> Dict[str, Any]:

    ctx = get_tool_context()
    visitor_id = ctx.get("visitor_id")
    if not visitor_id:
        return {"status": "failed", "summary": "Missing visitor context.", "data": {}}

    derived_query = (search_query or "").strip()
    all_docs = await _db_list_docs(visitor_id=int(visitor_id), query=derived_query, limit=200)
    if not all_docs:
        return {"status": "not_found", "summary": "No matching documents found in this visitor.", "data": {}}

    ranked = _rank_docs(all_docs, derived_query)[:limit_files] if derived_query else all_docs[:limit_files]

    sources: List[Dict[str, Any]] = []
    for d in ranked:
        content = _doc_content_snippet(d, limit_chars=sample_chars_per_doc, token_cap=tokens_per_doc)
        sources.append(
            {
                "title": (d.title or os.path.basename(d.file.name)),
                "file_name": os.path.basename(d.file.name),
                "updated_at": d.updated_at.isoformat(),
                "meta": d.meta or {},
                "content": content,
            }
        )

    analysis = await _llm_analyze_sources(question=_strip_ctrl(question), sources=sources)
    titles = ", ".join([s["title"] for s in sources])
    bullets = analysis.get("bullets") or []
    # Include meta summary for caller LLM
    meta_bits = "; ".join([_compact_meta_summary(s.get("meta")) for s in sources])
    first_line = f"Analyzed {len(sources)} document(s): {titles}. {meta_bits}"
    summary_out = (first_line + (("\n- " + "\n- ".join(bullets[:5])) if bullets else ""))[:1200]

    out_data: Dict[str, Any] = {"analysis": analysis, "sources": sources}

    return {"status": "ok", "summary": summary_out, "data": out_data}