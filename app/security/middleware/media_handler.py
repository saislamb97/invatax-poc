# security/middleware/media_handler.py

import json
import mimetypes
import re
from urllib.parse import quote, urljoin
from django.conf import settings
from django.http import HttpResponsePermanentRedirect


class SmartMediaMiddleware:
    """
    🔁 Request:
        - Redirect all /static/ and /media/ paths to S3 if enabled.
    📤 Response:
        - For API/GraphQL/WS responses with JSON:
            → Convert relative media paths to absolute URLs (S3 or local).
    """

    _static_media_regex = re.compile(r'/(static|media)/.*')
    _api_prefixes = ("/api", "/graphql", "/ws")

    def __init__(self, get_response):
        self.get_response = get_response
        self.use_s3 = getattr(settings, "USE_S3", False)
        self.s3_domain = getattr(settings, "S3_CUSTOM_DOMAIN", "").strip().rstrip("/")
        self.media_url = (getattr(settings, "MEDIA_URL", "/media/") or "/media/").rstrip("/") + "/"

    def __call__(self, request):
        path = request.path or ""

        # 🔁 REQUEST REDIRECT for /static/ or /media/
        if self.use_s3 and self.s3_domain:
            match = self._static_media_regex.search(path)
            if match:
                clean_path = path[match.start():].lstrip("/")  # "static/..." or "media/..."
                safe_path = quote(clean_path)  # handles spaces etc.
                redirect_url = f"https://{self.s3_domain}/{safe_path}"
                return HttpResponsePermanentRedirect(redirect_url)

        # ⏩ Process and capture response
        response = self.get_response(request)

        # 🚫 Only JSON responses on certain paths
        if not any(path.startswith(p) for p in self._api_prefixes):
            return response

        if "application/json" not in (response.get("Content-Type") or ""):
            return response

        # 📦 Try loading the JSON body
        try:
            payload = json.loads(response.content)
        except Exception:
            return response

        # 🔍 Check if value is a file path (not an absolute URL)
        def looks_like_file(value: str) -> bool:
            if "/" not in value:
                return False
            mime, _ = mimetypes.guess_type(value)
            return mime is not None

        # 🌐 Convert relative path to full URL (S3 or local)
        def to_absolute_url(path: str) -> str:
            if path.startswith("http://") or path.startswith("https://"):
                return path

            # Strip duplicate media_url if present
            rel_path = path
            if path.startswith(self.media_url):
                rel_path = path[len(self.media_url):]
            else:
                rel_path = path.lstrip("/")

            if self.use_s3 and self.s3_domain:
                return f"https://{self.s3_domain}/{rel_path}"
            return request.build_absolute_uri(urljoin(self.media_url, rel_path))

        # 🔄 Recursively process JSON object
        def transform(obj):
            if isinstance(obj, dict):
                return {k: transform(v) for k, v in obj.items()}
            if isinstance(obj, list):
                return [transform(v) for v in obj]
            if isinstance(obj, str) and looks_like_file(obj):
                return to_absolute_url(obj)
            return obj

        updated = transform(payload)

        # 📝 Return updated JSON response
        response.content = json.dumps(updated).encode("utf-8")
        response["Content-Length"] = str(len(response.content))
        return response
