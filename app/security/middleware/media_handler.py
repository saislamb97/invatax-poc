# security/middleware/media_handler.py

import os
import json
import mimetypes
import re
from urllib.parse import urljoin
from django.conf import settings
from django.http import HttpResponsePermanentRedirect


class SmartMediaMiddleware:
    """
    🔁 Request:
        - Handle backward-compatible static redirects (from env).
    📤 Response:
        - For API/GraphQL/WS responses with JSON:
            → Convert relative media paths to absolute URLs (no S3 redirects).
    """

    _api_prefixes = ("/api", "/graphql", "/ws")

    def __init__(self, get_response):
        self.get_response = get_response

        # Load mapping from environment (JSON string)
        raw_map = os.getenv("LEGACY_STATIC_REDIRECTS", "{}")
        try:
            self._legacy_redirects = json.loads(raw_map)
            if not isinstance(self._legacy_redirects, dict):
                self._legacy_redirects = {}
        except Exception:
            self._legacy_redirects = {}

        # Standard config
        self.media_url = (getattr(settings, "MEDIA_URL", "/media/") or "/media/").rstrip("/") + "/"

    def __call__(self, request):
        path = request.path or ""

        # 🧭 Step 1: Handle legacy redirects
        target = self._legacy_redirects.get(path)
        if target:
            return HttpResponsePermanentRedirect(target)

        # ⏩ Step 2: Normal request handling
        response = self.get_response(request)

        # 🚫 Step 3: Only post-process JSON responses for API/GraphQL/WS
        if not any(path.startswith(p) for p in self._api_prefixes):
            return response
        if "application/json" not in (response.get("Content-Type") or ""):
            return response

        # Try decoding JSON response
        try:
            payload = json.loads(response.content)
        except Exception:
            return response

        # Helper: detect possible file path
        def looks_like_file(value: str) -> bool:
            if "/" not in value:
                return False
            mime, _ = mimetypes.guess_type(value)
            return mime is not None

        # Helper: convert relative paths → absolute URLs (no S3 redirect)
        def to_absolute_url(p: str) -> str:
            if p.startswith(("http://", "https://")):
                return p

            # Normalize to relative portion
            rel_path = p[len(self.media_url):] if p.startswith(self.media_url) else p.lstrip("/")

            # If MEDIA_URL is absolute, join directly; else use request base
            if self.media_url.startswith(("http://", "https://")):
                return urljoin(self.media_url, rel_path)
            return request.build_absolute_uri(urljoin(self.media_url, rel_path))

        # Recursive transformation of all JSON fields
        def transform(obj):
            if isinstance(obj, dict):
                return {k: transform(v) for k, v in obj.items()}
            if isinstance(obj, list):
                return [transform(v) for v in obj]
            if isinstance(obj, str) and looks_like_file(obj):
                return to_absolute_url(obj)
            return obj

        updated = transform(payload)

        # Re-encode updated JSON
        response.content = json.dumps(updated).encode("utf-8")
        response["Content-Length"] = str(len(response.content))
        return response
