# api/exceptions.py
from __future__ import annotations
from typing import Any
from rest_framework.views import exception_handler as drf_exception_handler
from rest_framework.response import Response
from rest_framework import status as http
from rest_framework.exceptions import (
    APIException, ValidationError, NotFound, PermissionDenied,
    AuthenticationFailed, NotAuthenticated
)

def _stringify_detail(detail: Any) -> str:
    # DRF details can be list/dict; keep it readable
    if isinstance(detail, (list, tuple)):
        return " ; ".join([_stringify_detail(x) for x in detail])
    if isinstance(detail, dict):
        # show first field error line; retain full dict separately in "errors"
        try:
            k, v = next(iter(detail.items()))
            return f"{k}: {_stringify_detail(v)}"
        except StopIteration:
            return ""
    return str(detail)

def custom_exception_handler(exc, context):
    """Wrap all DRF errors into HTTP 200 with a normalized body."""
    resp = drf_exception_handler(exc, context)

    # Anything DRF didn’t recognize -> treat as server error
    if resp is None:
        return Response(
            {"status": "server_error", "message": _stringify_detail(str(exc))},
            status=200
        )

    # Map common exceptions to your status labels
    if isinstance(exc, ValidationError):
        payload = {
            "status": "bad_request",
            "message": _stringify_detail(exc.detail),
        }
        if isinstance(exc.detail, (dict, list)):
            payload["errors"] = exc.detail
        return Response(payload, status=200)

    if isinstance(exc, NotFound):
        return Response({"status": "not_found", "message": _stringify_detail(exc.detail)}, status=200)

    if isinstance(exc, (PermissionDenied, NotAuthenticated, AuthenticationFailed)):
        return Response({"status": "permission_denied", "message": _stringify_detail(exc.detail)}, status=200)

    if isinstance(exc, APIException):
        # Any other APIException (throttling, etc.)
        return Response({"status": "api_error", "message": _stringify_detail(exc.detail)}, status=200)

    # Fallback (shouldn't really hit because of the above branches)
    return Response({"status": "error", "message": _stringify_detail(exc.detail)}, status=200)
