# security/middleware/block_mobile.py
import re
from django.http import HttpResponse

MOBILE_UA = re.compile(
    r"(iphone|ipod|android|blackberry|fennec|iemobile|opera mini|mobile|webos|windows phone|palm)",
    re.IGNORECASE,
)

class BlockMobileDevicesMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        ua = (request.META.get("HTTP_USER_AGENT") or "").lower()
        if MOBILE_UA.search(ua):
            return HttpResponse(
                """
                <!doctype html><html lang="en"><head>
                <meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
                <title>Access Restricted</title>
                <style>
                  body{font-family:system-ui,-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;background:#f9fafb;color:#111827;padding:5rem 1.5rem;text-align:center}
                  h1{font-size:2rem;margin:0 0 .5rem}
                  p{max-width:560px;margin:0 auto;line-height:1.6}
                </style></head><body>
                <h1>Mobile Access Blocked</h1>
                <p>Access is restricted on mobile devices for security and compatibility reasons. Please use a desktop browser.</p>
                </body></html>
                """,
                status=403,
            )
        return self.get_response(request)
