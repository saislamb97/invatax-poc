# text_sanitize.py
import re
import logging
from typing import Optional
from num2words import num2words

logger = logging.getLogger(__name__)

# ──────────────────────────────
# STEP 0: Language normalization
# ──────────────────────────────
def _normalize_lang(lang: Optional[str]) -> str:
    """
    Normalize input language codes.
      - 'bm', 'id' -> 'ms'
      - strip locale suffixes (e.g. 'en-US' → 'en')
      - 'ms', 'en' remain valid
      - ANYTHING else falls back to 'ms'
    """
    lang = (lang or "ms").strip().lower()
    for sep in ("-", "_"):
        if sep in lang:
            lang = lang.split(sep)[0]
            break
    if lang in {"bm", "id"}:
        logger.info(f"[LANG] Normalized '{lang}' → 'ms'")
        return "ms"
    if lang in {"ms", "en"}:
        logger.info(f"[LANG] Normalized '{lang}' → '{lang}'")
        return lang
    logger.warning(f"[LANG] Unsupported language '{lang}', forcing to 'ms'.")
    return "ms"

def _num_lang_for_num2words(lang: str) -> str:
    """
    num2words doesn't support 'ms' (Malay), but supports 'id' (Indonesian).
    Use 'id' for Malay numbers; English remains 'en'.
    """
    return "id" if lang == "ms" else "en"


# ──────────────────────────────
# REGEXES (precompiled for speed)
# ──────────────────────────────
# numbers
PCT_RE = re.compile(r'(?<![\w/])([+\-]?\d{1,3}(?:,\d{3})*(?:\.\d+)?|[+\-]?\d+(?:\.\d+)?)\s?%(?![\w/])')
ORD_RE = re.compile(r'(?<![\w/])(\d{1,6})(st|nd|rd|th)\b', re.IGNORECASE)
LIST_MARKER_RE = re.compile(r'(?<!\w)(\d+)\.(?=\s|$)')
FRAC_RE = re.compile(r'(?<![\w/])(\d{1,3}(?:,\d{3})*|\d+)\/(\d{1,3}(?:,\d{3})*|\d+)(?![\w/])')
RANGE_RE = re.compile(
    r'(?<!\w)'
    r'([+\-]?\d{1,3}(?:,\d{3})*(?:\.\d+)?|[+\-]?\d+(?:\.\d+)?)'
    r'\-'
    r'([+\-]?\d{1,3}(?:,\d{3})*(?:\.\d+)?|[+\-]?\d+(?:\.\d+)?)'
    r'(?!\w)'
)
LEADING_DEC_RE = re.compile(r'(?<!\d)\.(\d+)\b')

# NOTE: prevent matching a number that is immediately followed by '.' (list markers already handled)
PLAIN_RE = re.compile(r'(?<!\w)([+\-]?\d{1,3}(?:,\d{3})*(?:\.\d+)?|[+\-]?\d+(?:\.\d+)?)(?!\w|\.)')

# links / contacts
URL_SCHEME_RE   = re.compile(r'\b(?:https?|ftp)://[^\s)]+', re.IGNORECASE)
URL_WWW_RE      = re.compile(r'\bwww\.[^\s)]+', re.IGNORECASE)
NAKED_DOMAIN_RE = re.compile(r'\b[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/[^\s)]+)?\b', re.IGNORECASE)
EMAIL_RE        = re.compile(r'\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b')
WA_SHORT_RE     = re.compile(r'\bhttps?://wa\.me/[^\s)]+', re.IGNORECASE)
PHONE_RE        = re.compile(r'(?<!\w)(?:\+?[\s\-()]*)?(?:\d[\s\-()]*){7,}\d(?!\w)')


# ──────────────────────────────
# helpers: num → words (safe)
# ──────────────────────────────
def _num_to_words(raw: str, lang: str) -> str:
    s = raw.replace(",", "")
    if s.startswith("."):  # allow leading decimals like ".5"
        s = "0" + s
    try:
        n = float(s) if "." in s else int(s)
        lang_num = _num_lang_for_num2words(lang)
        return num2words(n, lang=lang_num)
    except Exception as e:
        logger.warning(f"[NUM2WORDS] Failed '{raw}' ({lang}→{_num_lang_for_num2words(lang)}): {e}")
        return raw


# ──────────────────────────────
# STEP 1: Convert ALL kinds of numbers
# ──────────────────────────────
def _convert_all_numbers(text: str, lang: str) -> str:
    """
    Order matters: most specific → most general.
    Handles: %, ordinals, list markers, fractions, ranges, leading decimals, plain numbers.
    """
    percent_word = "peratus" if lang == "ms" else "percent"
    to_word      = "hingga"  if lang == "ms" else "to"
    frac_word    = "per"     if lang == "ms" else "over"

    # 1) Percentages (12.5%)
    def _pct_repl(m: re.Match) -> str:
        num = m.group(1)
        words = _num_to_words(num, lang)
        out = f"{words} {percent_word}"
        logger.info(f"[CONVERT %] '{m.group(0)}' → '{out}'")
        return out
    text = PCT_RE.sub(_pct_repl, text)

    # 2) Ordinals (21st, 3rd, ...)
    def _ord_repl(m: re.Match) -> str:
        n = m.group(1)
        try:
            lang_num = _num_lang_for_num2words(lang)
            out = num2words(int(n), to="ordinal", lang=lang_num)
        except Exception as e:
            logger.warning(f"[CONVERT ORD] Failed '{m.group(0)}' ({lang}→{_num_lang_for_num2words(lang)}): {e}")
            out = _num_to_words(n, lang)
        logger.info(f"[CONVERT ORD] '{m.group(0)}' → '{out}'")
        return out
    text = ORD_RE.sub(_ord_repl, text)

    # 3) List markers (1. 2. 3.)
    def _lm_repl(m: re.Match) -> str:
        raw = m.group(1)
        out = _num_to_words(raw, lang) + "."
        logger.info(f"[CONVERT LM] '{m.group(0)}' → '{out}'")
        return out
    text = LIST_MARKER_RE.sub(_lm_repl, text)

    # 4) Fractions (3/4)
    def _frac_repl(m: re.Match) -> str:
        a, b = m.group(1), m.group(2)
        a_w, b_w = _num_to_words(a, lang), _num_to_words(b, lang)
        out = f"{a_w} {frac_word} {b_w}"
        logger.info(f"[CONVERT FRAC] '{m.group(0)}' → '{out}'")
        return out
    text = FRAC_RE.sub(_frac_repl, text)

    # 5) Ranges (3-4, 1,000-2,000, 3.5-7.25)
    def _rng_repl(m: re.Match) -> str:
        a, b = m.group(1), m.group(2)
        out = f"{_num_to_words(a, lang)} {to_word} {_num_to_words(b, lang)}"
        logger.info(f"[CONVERT RNG] '{m.group(0)}' → '{out}'")
        return out
    text = RANGE_RE.sub(_rng_repl, text)

    # 6) Leading decimals (.5)
    def _lead_repl(m: re.Match) -> str:
        raw = "." + m.group(1)
        out = _num_to_words(raw, lang)
        logger.info(f"[CONVERT LDEC] '{raw}' → '{out}'")
        return out
    text = LEADING_DEC_RE.sub(_lead_repl, text)

    # 7) Plain numbers (signed, comma-grouped, decimals)
    def _plain_repl(m: re.Match) -> str:
        raw = m.group(1)
        out = _num_to_words(raw, lang)
        logger.info(f"[CONVERT NUM] '{raw}' → '{out}'")
        return out
    text = PLAIN_RE.sub(_plain_repl, text)

    return text


# ──────────────────────────────
# STEP 2: Remove links & contacts (no placeholders)
# ──────────────────────────────
def _remove_links_emails_phones(text: str) -> str:
    """
    Remove URLs, emails, WhatsApp shortlinks, phone numbers, naked domains.
    Deleted entirely (no placeholder). Abbreviations like 'U.S.' are preserved.
    """
    for pat in (WA_SHORT_RE, URL_SCHEME_RE, URL_WWW_RE, EMAIL_RE):
        text, count = pat.subn("", text)
        if count:
            logger.info(f"[CLEAN] Removed {count} match(es) for {pat.pattern}")

    def _remove_naked(m: re.Match) -> str:
        s = m.group(0)
        if re.match(r'^[A-Za-z]{2,4}\.$', s):  # e.g., "U.S."
            return s
        logger.info(f"[CLEAN] Removing naked domain: {s}")
        return ""
    text = NAKED_DOMAIN_RE.sub(_remove_naked, text)

    def _remove_phone(m: re.Match) -> str:
        candidate = m.group(0)
        digits = re.sub(r'\D', '', candidate)
        if 8 <= len(digits) <= 15:
            logger.info(f"[CLEAN] Removing phone number: {candidate}")
            return ""
        return candidate
    text = PHONE_RE.sub(_remove_phone, text)

    return text


# ──────────────────────────────
# PUBLIC: Pipeline
# ──────────────────────────────
def sanitize_and_verbalize_text(text: str, lang: str = "ms") -> str:
    """
    Pipeline:
      1) Convert all kinds of numbers (%, ordinals, list markers, fractions, ranges, decimals, plain)
      2) Remove links/emails/phones/domains (no placeholders)
    """
    if not text or not text.strip():
        logger.info("[SANITIZE] Empty text, nothing to process.")
        return text

    lang = _normalize_lang(lang)
    original = text

    text = _convert_all_numbers(text, lang)
    text = _remove_links_emails_phones(text)

    # whitespace tidy
    text = re.sub(r'[ \t]{2,}', ' ', text)   # collapse spaces
    text = re.sub(r'\n{3,}', '\n\n', text)   # collapse blank lines
    text = text.strip()

    logger.info(f"[SANITIZE] Before: {original}\n[SANITIZE] After:  {text}")
    return text
