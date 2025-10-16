from __future__ import annotations

import re
from urllib.parse import urlparse
from ipaddress import ip_address as _ip_parse

# Django / DRF
from django.db.models import QuerySet
from django.shortcuts import render
from django.contrib.auth.decorators import login_required

from rest_framework.generics import RetrieveAPIView, GenericAPIView
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.exceptions import ValidationError, NotFound
from rest_framework import status

# OpenAPI / Spectacular
from drf_spectacular.utils import (
    extend_schema,
    OpenApiParameter,
    OpenApiExample,
)

from agent.models import Agent
from memory.models import ApiUser, Visitor
from user.models import ApiClient
from api.serializers import AgentSerializer, ApiUserSerializer, VisitorSerializer
from api.permissions import HasValidAPIKeyAndAllowedOrigin

# ==========================================================
# Utility helpers
# ==========================================================
THREAD_ID_PATTERN = re.compile(r"user_[0-9a-f]{16}")


def is_valid_thread_id(value: str | None) -> bool:
    """Return True if value matches 'user_<16 hex>' pattern."""
    return bool(value and THREAD_ID_PATTERN.fullmatch(value))


def parse_int(value: str | None, default: int, min_value: int = 1, max_value: int = 100) -> int:
    """Safely parse and clamp an integer from query params."""
    try:
        return max(min_value, min(int(value), max_value))
    except (TypeError, ValueError):
        return default


def _get_client_ip(request) -> str | None:
    """Extract the client IP, handling reverse proxy headers."""
    xff = request.META.get("HTTP_X_FORWARDED_FOR")
    if xff:
        return xff.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR")


def _get_origin_host(request) -> str | None:
    """Extract the host portion of the Origin/Referer header."""
    origin = request.META.get("HTTP_ORIGIN") or request.META.get("HTTP_REFERER")
    if not origin:
        return None
    try:
        return urlparse(origin).netloc.split(":")[0].lower()
    except Exception:
        return None


def _get_api_client_from_request(request) -> ApiClient | None:
    """Extract and validate ApiClient from Authorization header."""
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Api-Key "):
        return None
    api_key = auth_header.replace("Api-Key ", "").strip()
    return ApiClient.objects.filter(api_key=api_key, is_active=True).first()


def get_or_create_valid_api_user(api_client: ApiClient, external_user_id: str) -> tuple[ApiUser, bool]:
    """
    Return (ApiUser, created_bool).
    - Reuse ApiUser for the same (api_client, external_user_id)
    - Create if missing
    """
    existing = ApiUser.objects.filter(api_client=api_client, external_user_id=external_user_id).first()
    if existing:
        return existing, False
    return ApiUser.objects.create(api_client=api_client, external_user_id=external_user_id), True


# ==========================================================
# Pagination
# ==========================================================
class DefaultPagination(PageNumberPagination):
    page_size = 10
    page_size_query_param = "page_size"
    max_page_size = 100

    def get_paginated_response(self, data):
        return Response({
            "status": "success",
            "message": "ok",
            "data": {
                "count": self.page.paginator.count,
                "next": self.get_next_link(),
                "previous": self.get_previous_link(),
                "results": data,
            }
        }, status=200)


# ==========================================================
# Agent — detail by bot_id
# ==========================================================
@extend_schema(
    summary="Get Agent (by bot_id)",
    description="Retrieve a single Agent object, including its avatar metadata.",
    parameters=[
        OpenApiParameter(
            name="bot_id",
            location=OpenApiParameter.PATH,
            description="Agent bot_id (UUID).",
            required=True,
            type={"type": "string", "format": "uuid"},
        )
    ],
    responses={200: AgentSerializer},
)
class AgentView(RetrieveAPIView):
    queryset = Agent.objects.select_related("avatar")
    serializer_class = AgentSerializer
    permission_classes = [HasValidAPIKeyAndAllowedOrigin]
    lookup_field = "bot_id"

    def retrieve(self, request, *args, **kwargs):
        try:
            instance = self.get_object()  # raises NotFound -> handled centrally
            data = self.get_serializer(instance).data
            return Response({"status": "success", "message": "ok", "data": data}, status=200)
        except Exception as e:
            # Anything unexpected -> let the exception handler wrap it
            raise


# ==========================================================
# ApiUser — create-or-get + ensure a Visitor
# ==========================================================
@extend_schema(
    summary="Create or Get ApiUser and ensure a Visitor exists",
    description=(
        "Creates (or reuses) an ApiUser for the calling ApiClient (via Api-Key header), "
        "ensures there is a Visitor associated with the supplied Agent (bot_id), "
        "then returns the ApiUser with **paginated Visitors**."
    ),
    request={
        "application/json": {
            "type": "object",
            "properties": {
                "external_user_id": {"type": "string"},
                "bot_id": {"type": "string", "format": "uuid"},
            },
            "required": ["external_user_id", "bot_id"],
        }
    },
    examples=[
        OpenApiExample(
            "Create or reuse ApiUser",
            value={
                "external_user_id": "partner_user_42",
                "bot_id": "6a97a3c4-5d25-47a8-bb31-b6f35c98e6b7",
            },
        )
    ],
    responses={200: ApiUserSerializer},
)
class ApiUserView(GenericAPIView):
    serializer_class = ApiUserSerializer
    permission_classes = [HasValidAPIKeyAndAllowedOrigin]
    pagination_class = DefaultPagination

    def post(self, request, *args, **kwargs):
        external_user_id = (request.data.get("external_user_id") or "").strip()
        bot_id = request.data.get("bot_id")

        if not external_user_id or not bot_id:
            # handled -> {"status":"bad_request", ...}
            raise ValidationError("'external_user_id' and 'bot_id' are required.")

        api_client = _get_api_client_from_request(request)
        if not api_client:
            raise ValidationError("Invalid or inactive API key.")

        try:
            agent = Agent.objects.select_related("user").get(bot_id=bot_id)
        except Agent.DoesNotExist:
            raise NotFound("Agent not found.")

        api_user, _created = get_or_create_valid_api_user(api_client, external_user_id)

        visitor = (
            Visitor.objects.filter(api_user=api_user, agent=agent)
            .order_by("-created_at")
            .first()
        )
        if not visitor:
            visitor = Visitor.objects.create(
                user=agent.user,
                agent=agent,
                api_user=api_user,
                ip_address=_get_client_ip(request),
                origin=_get_origin_host(request) or "",
            )

        visitors_qs = api_user.visitors.order_by("-created_at")
        paginator = self.pagination_class()
        visitors_page = paginator.paginate_queryset(visitors_qs, request)

        # The serializer can read 'visitors_page' from context to build results
        ser = self.get_serializer(api_user, context={"visitors_page": visitors_page})
        # paginator.get_paginated_response() already wraps with {"status":"success",...}
        return paginator.get_paginated_response(ser.data)



# ==========================================================
# Visitor — detail by thread_id with paginated Chats
# ==========================================================
@extend_schema(
    summary="Get Visitor (by thread_id) with paginated Chats",
    description="Return a Visitor identified by thread_id, including paginated chats.",
    parameters=[
        OpenApiParameter(
            name="thread_id",
            location=OpenApiParameter.PATH,
            description="Visitor thread_id (e.g. 'user_ab12cd34ef56gh78').",
            required=True,
            type=str,
        ),
        OpenApiParameter(
            name="page",
            location=OpenApiParameter.QUERY,
            description="Page number for chat pagination.",
            required=False,
            type=int,
        ),
        OpenApiParameter(
            name="page_size",
            location=OpenApiParameter.QUERY,
            description="Number of chat records per page (1–100).",
            required=False,
            type=int,
        ),
    ],
    responses={200: VisitorSerializer},
)
class VisitorView(RetrieveAPIView):
    serializer_class = VisitorSerializer
    # permission_classes = [HasValidAPIKeyAndAllowedOrigin]
    pagination_class = DefaultPagination
    lookup_field = "thread_id"

    def get_queryset(self) -> QuerySet[Visitor]:
        return Visitor.objects.select_related("agent", "api_user").prefetch_related("chats")

    def retrieve(self, request, *args, **kwargs):
        visitor = self.get_object()  # NotFound -> handled
        if not is_valid_thread_id(visitor.thread_id):
            raise ValidationError("Invalid thread_id format.")

        chats_qs = visitor.chats.order_by("-created_at")
        paginator = self.pagination_class()
        chats_page = paginator.paginate_queryset(chats_qs, request)
        data = self.get_serializer(visitor, context={"chats_page": chats_page}).data
        return paginator.get_paginated_response(data)


# ---------------------------------------------------------------------
# Simple test page (for admin quick verification)
# ---------------------------------------------------------------------
# @login_required
def testView(request):
    """Simple dev test endpoint to render a template."""
    return render(request, "test.html", {"user": request.user})
