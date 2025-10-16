# text_sanitize.py — UK-focused (en_GB)
import re
import html
import logging
import unicodedata
from dataclasses import dataclass, field
from typing import Optional, Dict, Tuple, Literal
from functools import lru_cache
from num2words import num2words

logger = logging.getLogger(__name__)

# ═══════════════════════════════════════════════════════════════════════════════
# CONFIG
# ═══════════════════════════════════════════════════════════════════════════════

RedactionMode = Literal["remove", "placeholder"]

@dataclass(frozen=True)
class SanitizeOptions:
    # core toggles
    remove_markdown: bool = True
    remove_emojis: bool = True
    remove_social_tags: bool = True
    strip_html_tags: bool = True
    unescape_html_entities: bool = True
    normalize_whitespace: bool = True
    normalize_punctuation: bool = True
    remove_links_emails_phones: bool = True
    convert_numbers: bool = True
    max_collapse_newlines: int = 2

    # UK-specific behaviours
    redact_mode: RedactionMode = "placeholder"  # "placeholder" or "remove"
    link_placeholder: str = "[LINK]"
    email_placeholder: str = "[EMAIL]"
    phone_placeholder: str = "[PHONE]"
    money_placeholder: Optional[str] = None  # set to "[AMOUNT]" to avoid verbalising £
    time_reads_with_hours: bool = False  # "14:30" → "fourteen thirty" (True: "fourteen thirty hours")

    # idioms/overrides for slash-numbers etc. (UK market)
    idioms_en: Dict[str, str] = field(default_factory=lambda: {
        "24/7": "twenty four seven",
        "16/9": "sixteen by nine",
        "4/3": "four by three",
    })


# ═══════════════════════════════════════════════════════════════════════════════
# CONSTANTS / REGEXES
# ═══════════════════════════════════════════════════════════════════════════════

# numbers (UK)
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
PLAIN_RE = re.compile(r'(?<!\w)([+\-]?\d{1,3}(?:,\d{3})*(?:\.\d+)?|[+\-]?\d+(?:\.\d+)?)(?!\w|\.)')

VERSION_TOKEN_RE = re.compile(r'^\d+(?:\.\d+){2,}$')  # e.g., 1.2.3

# currency £… (pounds/pence)
GBP_RE = re.compile(r'£\s*([0-9]{1,3}(?:,[0-9]{3})*|[0-9]+)(?:\.(\d{1,2}))?\b')

# times (24h typical in UK)
TIME_RE = re.compile(r'\b([01]?\d|2[0-3]):([0-5]\d)\b')

# dates (UK dd/mm/yyyy or dd/mm/yy) — guard against accidental fraction reads
DATE_SLASH_RE = re.compile(r'\b([0-3]?\d)/([01]?\d)/(?:\d{2}|\d{4})\b')

# links / contacts
URL_SCHEME_RE   = re.compile(r'\b(?:https?|ftp)://[^\s)]+', re.IGNORECASE)
URL_WWW_RE      = re.compile(r'\bwww\.[^\s)]+', re.IGNORECASE)
NAKED_DOMAIN_RE = re.compile(r'\b[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/[^\s)]+)?\b', re.IGNORECASE)
EMAIL_RE        = re.compile(r'\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b')
# UK-ish phones: +44… or 0… with 9–11 digits total after cleaning
PHONE_RE        = re.compile(r'(?<!\w)(?:\+44\s?\d{9,11}|0\s?(?:\d\s?){9,11})(?!\w)')

# markdown
FENCED_CODE_BLOCK_RE = re.compile(r'```.*?```', re.DOTALL)
MD_IMAGE_RE          = re.compile(r'!\[.*?\]\(.*?\)')
MD_LINK_RE           = re.compile(r'\[([^\]]+)\]\([^)]+\)')
MD_BOLD_ITALIC_RE    = re.compile(r'(\*\*|__)(.*?)\1', re.DOTALL)
MD_ITALIC_RE         = re.compile(r'(\*|_)(.*?)\1', re.DOTALL)
MD_INLINE_CODE_RE    = re.compile(r'`([^`]+)`')
MD_HEADING_RE        = re.compile(r'^\s{0,3}#+\s*(.*)', re.MULTILINE)
MD_LIST_RE           = re.compile(r'^\s*([-*+]|(\d+\.))\s+', re.MULTILINE)
MD_BLOCKQUOTE_RE     = re.compile(r'^\s*>+\s?', re.MULTILINE)
MD_TABLE_BORDER_RE   = re.compile(r'^\s*\|?(?:\s*:?-+:?\s*\|)+\s*$', re.MULTILINE)

# social
AT_HANDLE_RE         = re.compile(r'(?<!\w)@[A-Za-z0-9_]{2,}\b')
HASHTAG_RE           = re.compile(r'(?<!\w)#[\w-]{2,}\b')

# emojis & symbols
EMOJI_RE             = re.compile(
    r'['
    r'\U0001F300-\U0001FAFF'
    r'\U00002700-\U000027BF'
    r'\U00002600-\U000026FF'
    r'\U0001F1E6-\U0001F1FF'
    r']+', flags=re.UNICODE
)

# punctuation / whitespace
DASHES_RE            = re.compile(r'[–—―]+')
ELLIPSIS_RE          = re.compile(r'…')
SMART_QUOTES_RE      = re.compile(r'[“”«»„‟]+|[‘’‹›‚‛]+')
MULTI_PUNCT_RE       = re.compile(r'([!?.]){2,}')
SPACES_AROUND_PUNCT  = re.compile(r'\s+([,;:])')

MULTI_SPACE_RE       = re.compile(r'[ \t]{2,}')
MULTI_NEWLINES_RE    = re.compile(r'\n{3,}')

# years (standalone 1000–2099 → “nineteen ninety-nine”, “two thousand and five”)
YEAR_RE              = re.compile(r'\b(1[0-9]{3}|20[0-9]{2})\b')


# ═══════════════════════════════════════════════════════════════════════════════
# helpers: UK number words
# ═══════════════════════════════════════════════════════════════════════════════
def _num_lang_for_num2words(_: str = "en") -> str:
    # Always use British English for consistent “and” (e.g., one hundred and one)
    return "en_GB"

@lru_cache(maxsize=4096)
def _num_to_words_cached(n_key: Tuple[str]) -> str:
    (raw,) = n_key
    s = raw.replace(",", "")
    if s.startswith("."):
        s = "0" + s
    try:
        n = float(s) if "." in s else int(s)
        return num2words(n, lang=_num_lang_for_num2words())
    except Exception as e:
        logger.warning(f"[NUM2WORDS] Failed '{raw}' (en_GB): {e}")
        return raw

def _num_to_words(raw: str) -> str:
    return _num_to_words_cached((raw,))


def _ordinal_to_words(n_str: str) -> str:
    try:
        return num2words(int(n_str), to="ordinal", lang=_num_lang_for_num2words())
    except Exception:
        return _num_to_words(n_str)

def _year_to_words(y_str: str) -> str:
    try:
        return num2words(int(y_str), to="year", lang=_num_lang_for_num2words())
    except Exception:
        return _num_to_words(y_str)

def _looks_like_version(token_env: str) -> bool:
    return bool(VERSION_TOKEN_RE.match(token_env))

def _idiom_map(opts: SanitizeOptions) -> Dict[str, str]:
    return opts.idioms_en


# ═══════════════════════════════════════════════════════════════════════════════
# STEP 1: Convert numbers (UK-centric)
# ═══════════════════════════════════════════════════════════════════════════════
def _convert_all_numbers(text: str, opts: SanitizeOptions) -> str:
    percent_word, to_word, frac_word = "percent", "to", "over"
    idioms = _idiom_map(opts)

    # Money first (prevents later number mutations)
    def _gbp_repl(m: re.Match) -> str:
        raw = m.group(0)
        pounds = m.group(1).replace(",", "")
        pence = m.group(2)
        if opts.money_placeholder:
            logger.info(f"[£] Redacting amount '{raw}'")
            return opts.money_placeholder
        try:
            p_int = int(pounds)
            if pence is None:
                out = f"{num2words(p_int, lang=_num_lang_for_num2words())} pounds"
            else:
                c_int = int(pence.ljust(2, "0"))  # ".5" → 50p
                if c_int == 0:
                    out = f"{num2words(p_int, lang=_num_lang_for_num2words())} pounds"
                else:
                    pounds_part = f"{num2words(p_int, lang=_num_lang_for_num2words())} pounds" if p_int else ""
                    pence_part = f"{num2words(c_int, lang=_num_lang_for_num2words())} pence"
                    out = f"{pounds_part} and {pence_part}".strip(" and ")
            logger.info(f"[£] '{raw}' → '{out}'")
            return out
        except Exception:
            return raw
    text = GBP_RE.sub(_gbp_repl, text)

    # Percentages
    def _pct_repl(m: re.Match) -> str:
        num = m.group(1)
        words = _num_to_words(num)
        out = f"{words} {percent_word}"
        logger.info(f"[CONVERT %] '{m.group(0)}' → '{out}'")
        return out
    text = PCT_RE.sub(_pct_repl, text)

    # Ordinals
    text = ORD_RE.sub(lambda m: _ordinal_to_words(m.group(1)), text)

    # UK dates guard (dd/mm/yyyy) — leave as-is
    # (Do this by temporarily shielding dates so FRAC_RE won’t touch them)
    SHIELD = "\uFFFF"
    shields = {}
    def _shield_date(m: re.Match) -> str:
        k = f"{SHIELD}{len(shields)}{SHIELD}"
        shields[k] = m.group(0)
        logger.info(f"[DATE] Shielding '{m.group(0)}'")
        return k
    text = DATE_SLASH_RE.sub(_shield_date, text)

    # Times HH:MM → “fourteen thirty (hours)”
    def _time_repl(m: re.Match) -> str:
        hh, mm = m.group(1), m.group(2)
        try:
            h = int(hh)
            m_ = int(mm)
            h_words = _num_to_words(str(h))
            m_words = (_num_to_words(str(m_)) if m_ != 0 else "hundred")
            spoken = f"{h_words} {('oh ' if m_ < 10 and m_ != 0 else '')}{_num_to_words(mm) if m_ else 'hundred'}"
            # Tidy: replace double spaces
            spoken = " ".join(spoken.split())
            if opts.time_reads_with_hours:
                spoken += " hours"
            logger.info(f"[TIME] '{m.group(0)}' → '{spoken}'")
            return spoken
        except Exception:
            return m.group(0)
    text = TIME_RE.sub(_time_repl, text)

    # Slash numbers: idioms / fractions (but not versions, dates already shielded)
    def _frac_repl(m: re.Match) -> str:
        raw = m.group(0)
        a, b = m.group(1), m.group(2)

        # idiom override
        if raw in idioms:
            out = idioms[raw]
            logger.info(f"[FRAC:IDIOM] '{raw}' → '{out}'")
            return out

        # default fraction
        a_w, b_w = _num_to_words(a), _num_to_words(b)
        out = f"{a_w} {frac_word} {b_w}"
        logger.info(f"[FRAC] '{raw}' → '{out}'")
        return out
    text = FRAC_RE.sub(_frac_repl, text)

    # Ranges
    text = RANGE_RE.sub(lambda m: f"{_num_to_words(m.group(1))} {to_word} {_num_to_words(m.group(2))}", text)

    # Leading decimals
    text = LEADING_DEC_RE.sub(lambda m: _num_to_words("." + m.group(1)), text)

    # Standalone years (after shields so we catch isolated 1999, 2005)
    text = YEAR_RE.sub(lambda m: _year_to_words(m.group(1)), text)

    # Plain numbers (skip obvious version environments like “v1.2.3”)
    def _plain_repl(m: re.Match) -> str:
        raw = m.group(1)
        span_start, span_end = m.span(1)
        left = text[max(0, span_start-5):span_start]
        right = text[span_end:span_end+6]
        env = (left + raw + right).strip()
        if _looks_like_version(env):
            logger.info(f"[NUM:VERSION-GUARD] Skipping '{env}'")
            return raw
        out = _num_to_words(raw)
        logger.info(f"[NUM] '{raw}' → '{out}'")
        return out
    text = PLAIN_RE.sub(_plain_repl, text)

    # Unshield dates
    for k, v in shields.items():
        text = text.replace(k, v)

    return text


# ═══════════════════════════════════════════════════════════════════════════════
# STEP 2: Links, emails, phones (UK) — remove or placeholder
# ═══════════════════════════════════════════════════════════════════════════════
def _maybe_replace(found: str, placeholder: str, mode: RedactionMode) -> str:
    if mode == "placeholder":
        return placeholder
    return ""

def _remove_links_emails_phones(text: str, opts: SanitizeOptions) -> str:
    # URLs (scheme + www)
    for pat, ph in ((URL_SCHEME_RE, opts.link_placeholder), (URL_WWW_RE, opts.link_placeholder)):
        text, count = pat.subn(lambda _: _maybe_replace("", ph, opts.redact_mode), text)
        if count:
            logger.info(f"[REDACT] URLs: {count}")

    # Naked domains (avoid abbreviations like U.K.)
    def _remove_naked(m: re.Match) -> str:
        s = m.group(0)
        if re.match(r'^[A-Za-z]{1,3}\.$', s):
            return s
        return _maybe_replace(s, opts.link_placeholder, opts.redact_mode)
    text = NAKED_DOMAIN_RE.sub(_remove_naked, text)

    # Emails
    text, ec = EMAIL_RE.subn(lambda _: _maybe_replace("", opts.email_placeholder, opts.redact_mode), text)
    if ec:
        logger.info(f"[REDACT] Emails: {ec}")

    # UK-ish phones
    text, pc = PHONE_RE.subn(lambda _: _maybe_replace("", opts.phone_placeholder, opts.redact_mode), text)
    if pc:
        logger.info(f"[REDACT] Phones: {pc}")

    return text


# ═══════════════════════════════════════════════════════════════════════════════
# STEP 3: Markdown
# ═══════════════════════════════════════════════════════════════════════════════
def _remove_markdown(text: str) -> str:
    text, n = FENCED_CODE_BLOCK_RE.subn("", text)
    if n:
        logger.info(f"[MD] Removed {n} fenced code block(s)")
    text = MD_IMAGE_RE.sub("", text)
    text = MD_LINK_RE.sub(r"\1", text)
    text = MD_BOLD_ITALIC_RE.sub(r"\2", text)
    text = MD_ITALIC_RE.sub(r"\2", text)
    text = MD_INLINE_CODE_RE.sub(r"\1", text)
    text = MD_HEADING_RE.sub(r"\1", text)
    text = MD_LIST_RE.sub("", text)
    text = MD_BLOCKQUOTE_RE.sub("", text)
    text = MD_TABLE_BORDER_RE.sub("", text)
    return text


# ═══════════════════════════════════════════════════════════════════════════════
# STEP 4: Social tags
# ═══════════════════════════════════════════════════════════════════════════════
def _remove_social_tags(text: str) -> str:
    text, a = AT_HANDLE_RE.subn("", text)
    text, h = HASHTAG_RE.subn("", text)
    if a or h:
        logger.info(f"[SOCIAL] Removed {a} @handle(s), {h} #hashtag(s)")
    return text


# ═══════════════════════════════════════════════════════════════════════════════
# STEP 5: HTML
# ═══════════════════════════════════════════════════════════════════════════════
def _strip_html_tags(text: str) -> str:
    return re.sub(r"<[^>]+>", "", text)

def _unescape_html_entities(text: str) -> str:
    return html.unescape(text)


# ═══════════════════════════════════════════════════════════════════════════════
# STEP 6: Emoji & control chars
# ═══════════════════════════════════════════════════════════════════════════════
def _remove_emojis_and_controls(text: str) -> str:
    text = EMOJI_RE.sub("", text)
    text = "".join(ch for ch in text if unicodedata.category(ch)[0] != "C")
    return text


# ═══════════════════════════════════════════════════════════════════════════════
# STEP 7: Punctuation / whitespace
# ═══════════════════════════════════════════════════════════════════════════════
def _normalize_punctuation(text: str) -> str:
    text = DASHES_RE.sub("-", text)
    text = ELLIPSIS_RE.sub("...", text)
    text = SMART_QUOTES_RE.sub(
        lambda m: "'" if any(c in m.group(0) for c in "‘‚‹‛") else '"', text
    )
    text = MULTI_PUNCT_RE.sub(lambda m: m.group(0)[0], text)
    text = SPACES_AROUND_PUNCT.sub(r"\1", text)
    return text

def _normalize_whitespace(text: str, max_newlines: int = 2) -> str:
    text = MULTI_SPACE_RE.sub(" ", text)
    if max_newlines < 1:
        max_newlines = 1
    text = re.sub(r"\n{" + str(max_newlines + 1) + r",}", "\n" * max_newlines, text)
    return text.strip()


# ═══════════════════════════════════════════════════════════════════════════════
# PUBLIC
# ═══════════════════════════════════════════════════════════════════════════════
def sanitize_and_verbalize_text(
    text: str,
    lang: str = "en_GB",  # ignored, forced to UK
    options: SanitizeOptions = SanitizeOptions(),
) -> str:
    """
    UK-focused pipeline:
      1) £ amounts, %, ordinals, times (HH:MM), slash-idioms/fractions (24/7, 16/9), ranges, leading decimals,
         standalone years, then plain numbers (with guards for versions & dates).
      2) Redact links/emails/phones as placeholders or remove.
      3) Strip Markdown.
      4) Remove social tags.
      5) Unescape HTML entities, strip tags.
      6) Remove emojis & control chars.
      7) Normalise punctuation.
      8) Normalise whitespace.
    """
    if not text or not text.strip():
        logger.info("[SANITIZE] Empty text, nothing to process.")
        return text

    original = text

    # 5a) early unescape
    if options.unescape_html_entities:
        text = _unescape_html_entities(text)

    # 3) Markdown
    if options.remove_markdown:
        text = _remove_markdown(text)

    # 5b) strip HTML
    if options.strip_html_tags:
        text = _strip_html_tags(text)

    # 1) numbers (UK)
    if options.convert_numbers:
        text = _convert_all_numbers(text, options)

    # 2) links/emails/phones
    if options.remove_links_emails_phones:
        text = _remove_links_emails_phones(text, options)

    # 4) social
    if options.remove_social_tags:
        text = _remove_social_tags(text)

    # 6) emojis/controls
    if options.remove_emojis:
        text = _remove_emojis_and_controls(text)

    # 7) punctuation
    if options.normalize_punctuation:
        text = _normalize_punctuation(text)

    # 8) whitespace
    if options.normalize_whitespace:
        text = _normalize_whitespace(text, options.max_collapse_newlines)

    logger.info(f"[SANITIZE] Before: {original}\n[SANITIZE] After:  {text}")
    return text
