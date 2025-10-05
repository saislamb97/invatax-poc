from django.utils.text import slugify
from typing import List
import json
import re
from django.conf import settings
from django.contrib.staticfiles.storage import staticfiles_storage


# ===========================
#         Path Utils
# ===========================
def avatar_upload_path(instance, filename):
    safe_name = slugify(getattr(instance, "name", "") or "avatar")
    ext = (filename.rsplit(".", 1)[-1] or "").lower()
    subfolder = "thumbnail" if ext in {"jpg", "jpeg", "png", "webp"} else "webgl"
    return f"avatar/{safe_name}/{subfolder}/{filename}"

def agent_upload_path(instance, filename):
    safe_name = slugify(getattr(instance, "name", "") or "agent")
    ext = (filename.rsplit(".", 1)[-1] or "").lower()
    subfolder = "thumbnail" if ext in {"jpg", "jpeg", "png", "webp"} else "webgl"
    return f"agent/{safe_name}/{subfolder}/{filename}"

def voice_upload_path(instance, filename):
    safe_name = slugify(getattr(instance, "name", "") or "voice")
    return f"voice/{safe_name}/{filename}"

def agent_desktop_upload_path(instance, filename):
    """
    Upload path for desktop agent files.
    Example: agent/my-agent/desktop/filename.png
    """
    safe_name = slugify(getattr(instance, "name", "") or "agent")
    return f"agent/{safe_name}/desktop/{filename}"

def agent_mobile_upload_path(instance, filename):
    """
    Upload path for mobile agent files.
    Example: agent/my-agent/mobile/filename.png
    """
    safe_name = slugify(getattr(instance, "name", "") or "agent")
    return f"agent/{safe_name}/mobile/{filename}"



# ===========================
#      For Static url and Agent Model
# ===========================

# _abs: Ensure a URL is absolute; use request origin if available, else prefix BASE_URL (keeps http/https/data as-is).
def _abs(url: str, request=None) -> str:
    """Return a full absolute URL. Keep http(s)/data: as-is."""
    if not url or url.startswith(("http://", "https://", "data:")):
        return url
    if request is not None:
        return request.build_absolute_uri(url if url.startswith("/") else f"/{url}")
    base = settings.BASE_URL.rstrip("/")
    if not url.startswith("/"):
        url = "/" + url
    return f"{base}{url}"

# _static_base_url: Produce a fully-qualified STATIC base; if STATIC_URL is absolute use it, otherwise prefix with BASE_URL.
def _static_base_url() -> str:
    """
    Fully-qualified STATIC base:
    - If STATIC_URL is absolute (CDN/S3), use it.
    - Else prefix BASE_URL.
    """
    su = settings.STATIC_URL
    if su.startswith(("http://", "https://")):
        return su.rstrip("/")
    return f"{settings.BASE_URL.rstrip('/')}{('/' if not su.startswith('/') else '')}{su.rstrip('/')}"

# get_preset_thumbnails: Return absolute, storage-aware URLs for preset thumbnails (works with assets/, /static, S3/CDN).
def get_preset_thumbnails(request=None) -> List[str]:
    """
    Storage-aware and ALWAYS absolute.
    Looks up files from STATICFILES_DIRS (e.g. assets/...) or app 'static/' dirs.
    """
    rel = [
        "img/thumbnail/1.png",
        "img/thumbnail/2.png",
        "img/thumbnail/3.png",
        "img/thumbnail/4.png",
    ]
    urls = []
    for p in rel:
        try:
            u = staticfiles_storage.url(p)  # may be absolute (CDN) or /static/...
        except Exception:
            u = f"{_static_base_url()}/{p}"  # fallback, no hard-coded '/static'
        urls.append(_abs(u, request))        # ensure absolute if it wasn't
    return urls

# with_static_base: Normalize any input path/URL to an absolute static URL via storage, falling back to BASE_URL+STATIC_URL.
def with_static_base(url_or_path: str, request=None) -> str:
    """
    Normalize any input (relative, /static/..., or absolute) to a full absolute URL.
    """
    if not url_or_path or url_or_path.startswith(("http://", "https://", "data:")):
        return url_or_path
    rel = url_or_path.lstrip("/")
    if rel.startswith("static/"):
        rel = rel[len("static/"):]
    try:
        storage_url = staticfiles_storage.url(rel)
    except Exception:
        storage_url = f"{_static_base_url()}/{rel}"
    return _abs(storage_url, request)

# default_selected_thumbnail: Callable model default that returns an absolute URL for the first preset thumbnail.
def default_selected_thumbnail() -> str:
    """
    Callable default for model field — always full absolute URL.
    """
    try:
        url = staticfiles_storage.url("img/thumbnail/1.png")
    except Exception:
        url = f"{_static_base_url()}/img/thumbnail/1.png"

    return _abs(url)

def is_media_url(value: str) -> bool:
    """True if value points under MEDIA_URL (works for /media/... or absolute CDN media URLs)."""
    if not value:
        return False
    mu = settings.MEDIA_URL.rstrip("/")
    return value.startswith(mu) or value.startswith("/" + mu.lstrip("/"))

def absolutize_media(value: str, request=None) -> str:
    """
    Make a media URL absolute. If it's already absolute (S3/CDN), return as-is.
    If it's '/media/...', prefix BASE_URL or request origin.
    """
    if not value:
        return value
    if value.startswith(("http://", "https://", "data:")):
        return value  # already absolute
    # ensure leading slash, then prefix origin
    path = value if value.startswith("/") else "/" + value
    if request:
        return request.build_absolute_uri(path)
    base = settings.BASE_URL.rstrip("/")
    return f"{base}{path}"

HEX_RE = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")

DEFAULT_HEADERBG = {
    "mode": "solid",
    "solid": "#3b82f6",
    "gradient": {
        "type": "linear",
        "angle": 90,
        "stops": [
            {"color": "#3b82f6", "pos": 0},
            {"color": "#60a5fa", "pos": 100},
        ],
    },
}


def _parse_headerbg(raw: str | None) -> dict:
    """
    Accept either a JSON string of the canonical schema or a hex string like '#3b82f6'.
    Returns a dict that fits the JSONField shape.
    """
    if not raw:
        return DEFAULT_HEADERBG
    s = raw.strip()

    # JSON path
    if s.startswith("{") and s.endswith("}"):
        try:
            obj = json.loads(s)
            if isinstance(obj, dict) and (
                obj.get("mode") in ("solid", "gradient") or obj.get("solid")
            ):
                return obj
        except Exception:
            pass

    # Hex path
    if HEX_RE.match(s):
        return {
            "mode": "solid",
            "solid": s,
            "gradient": {
                "type": "linear",
                "angle": 90,
                "stops": [
                    {"color": s, "pos": 0},
                    {"color": s, "pos": 100},
                ],
            },
        }

    # Fallback
    return DEFAULT_HEADERBG


def default_headerbg():
    """
    Canonical schema:
    {
      "mode": "solid" | "gradient",
      "solid": "#3b82f6",
      "gradient": {
        "type": "linear" | "conic",
        "angle": 90,             # degrees
        "stops": [{"color":"#hex","pos":0..100}, ...]
      }
    }
    """
    return {
        "mode": "solid",
        "solid": "#3b82f6",
        "gradient": {
            "type": "linear",
            "angle": 90,
            "stops": [
                {"color": "#3b82f6", "pos": 0},
                {"color": "#60a5fa", "pos": 100},
            ],
        },
    }