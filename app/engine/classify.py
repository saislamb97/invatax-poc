from __future__ import annotations
import json
from typing import Any, Dict, List, Optional, Tuple
import regex

_ABBR = {
    "mr.","mrs.","ms.","dr.","prof.","sr.","jr.","st.","vs.","etc.",
    "e.g.","i.e.","a.m.","p.m.","u.s.","u.k.","no.","inc.","dept.","fig."
}
_SENTENCE_END_RE = regex.compile(
    r"""(?<!\b(?:{}))(?<=[.!?؟。！？])(?=\s|["')\]]|$)""".format(
        "|".join(regex.escape(a[:-1]) for a in _ABBR)
    ),
    flags=regex.VERBOSE | regex.IGNORECASE,
)

def extract_sentences(buffer: str) -> Tuple[List[str], str]:
    if not (buffer or "").strip():
        return [], ""
    parts = _SENTENCE_END_RE.split(buffer)
    parts = [p.strip() for p in parts if p.strip()]
    return (parts[:-1], parts[-1]) if len(parts) > 1 else ([], buffer)

ALLOWED_QUESTION_TYPES = (
    "Tax_Filing",
    "Tax_Refund",
    "Tax_Compliance",
    "General_Other",
)

_CLASSIFY_RE = regex.compile(r"""\s*\[\[CLASSIFY\]\]\s*(\{.*\})\s*$""", flags=regex.DOTALL)
_CLASSIFY_PARTIAL_RE = regex.compile(r"""\s*\[\[CLASSIFY\]\]\s*(\{.*)\Z""", flags=regex.DOTALL)

def _filter_types(value) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        types = [value]
    elif isinstance(value, list):
        types = [str(x) for x in value]
    else:
        types = []
    types = [t for t in types if t in ALLOWED_QUESTION_TYPES]
    return types or ["General_Other"]

def extract_question_types(text: str) -> Tuple[str, List[str], Optional[dict]]:
    s = text or ""
    m = _CLASSIFY_RE.search(s)
    if not m:
        return s, [], None
    json_str = m.group(1).strip()
    clean_text = s[: m.start()].rstrip()
    try:
        payload = json.loads(json_str)
    except Exception:
        return clean_text, ["General_Other"], None
    return clean_text, _filter_types(payload.get("question_type")), payload

def strip_and_split_streaming(
    buffer: str,
    *,
    carry_partial: Optional[str] = None,
) -> Tuple[List[str], str, Optional[List[str]], Optional[Dict[str, Any]]]:
    text = buffer or ""

    if carry_partial:
        last = text.rfind(carry_partial)
        if last >= 0:
            text = text[:last] + text[last + len(carry_partial):]

    m_full = _CLASSIFY_RE.search(text)
    if m_full:
        pre = text[: m_full.start()]
        json_str = m_full.group(1).strip()
        try:
            payload = json.loads(json_str)
            qtypes = _filter_types(payload.get("question_type"))
            raw_payload = payload
        except Exception:
            qtypes = ["General_Other"]
            raw_payload = None

        if not pre.strip():
            return [], "", qtypes, raw_payload
        parts = _SENTENCE_END_RE.split(pre)
        parts = [p.strip() for p in parts if p.strip()]
        residual = parts[-1] if len(parts) > 1 else pre
        return parts[:-1], residual, qtypes, raw_payload

    m_partial = _CLASSIFY_PARTIAL_RE.search(text)
    if m_partial:
        tail = m_partial.group(0)
        visible = text[: m_partial.start()]
        if not visible.strip():
            return [], tail, None, None
        parts = _SENTENCE_END_RE.split(visible)
        parts = [p.strip() for p in parts if p.strip()]
        residual = (parts[-1] if len(parts) > 1 else visible) + tail
        return parts[:-1], residual, None, None

    # ✅ ALWAYS return 4 values here
    if not text.strip():
        return [], "", None, None
    parts = _SENTENCE_END_RE.split(text)
    parts = [p.strip() for p in parts if p.strip()]
    if len(parts) > 1:
        return parts[:-1], parts[-1], None, None
    return [], text, None, None
