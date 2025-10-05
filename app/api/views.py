# views.py
from __future__ import annotations

from datetime import timedelta, datetime
from typing import Optional

# Django / DRF
from django.core.paginator import Paginator
from django.db.models import QuerySet
from django.http import Http404, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import render
from django.utils import timezone
from django.utils.dateparse import parse_datetime, parse_date

from rest_framework import viewsets, mixins, permissions, decorators, response, status, filters
from rest_framework import serializers as drf_s  # avoid name clash with .serializers
from rest_framework.authentication import SessionAuthentication
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

# Allauth decorators (used in non-API test view)
from allauth.account.decorators import verified_email_required, login_required

# OpenAPI / Spectacular
from drf_spectacular.utils import (
    extend_schema,
    OpenApiParameter,
    OpenApiResponse,
    OpenApiExample,
    inline_serializer,
)

# Project
from agent.selectors import get_agent
from memory.models import Chat
from notify.models import Notification
from .serializers import AgentSerializer, ChatSerializer, DashboardSerializer, NotificationSerializer
from .permissions import AllowIfOriginOrIPWhitelisted
from .dashboard import get_dashboard_data
from security.decorators.billing import (
    require_subscription,
    require_package,
    require_billing_cycle,
    require_active_or_grace,
    require_quota,
)
from billing.models import Package


# ---------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------
def _parse_dt(value: Optional[str], default: datetime) -> datetime:
    """Accept ISO datetime or YYYY-MM-DD; return aware dt in current TZ."""
    if not value:
        return default
    dt = parse_datetime(value)
    if dt is None:
        d = parse_date(value)
        if d is None:
            return default
        dt = datetime(d.year, d.month, d.day)
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt, timezone.get_current_timezone())
    return dt


# ---------------------------------------------------------------------
# Agent: connect a visitor to an agent (read-only) with pagination
# ---------------------------------------------------------------------
class AgentConnectView(APIView):
    """
    Read-only endpoint:
      - GET /api/agent-connect?bot_id=<uuid>&visitor_id=<str>[&page=1][&page_size=20]
      - Page 1 (default): { agent, chats, pagination }
      - Page > 1:         { chats }
    """
    authentication_classes: list = []  # Authenticated via website/IP whitelisting
    permission_classes = [AllowIfOriginOrIPWhitelisted]
    http_method_names = ["get"]

    @extend_schema(
        tags=["Agent Connect"],
        summary="Fetch agent and visitor chats (page 1 includes agent; later pages return chats only)",
        description=(
            "Returns the Agent (with avatar assets and appearance) and the paginated Chat history "
            "for the given visitor_id. Access is allowed only if the request Origin or client IP is "
            "present in the agent's whitelisted websites."
        ),
        parameters=[
            OpenApiParameter(name="bot_id", type=str, required=True, location=OpenApiParameter.QUERY,
                             description="Agent UUID (Agent.bot_id)"),
            OpenApiParameter(name="visitor_id", type=str, required=True, location=OpenApiParameter.QUERY,
                             description="Opaque visitor identifier (Chat.visitor_id)"),
            OpenApiParameter(name="page", type=int, required=False, location=OpenApiParameter.QUERY,
                             description="Page number (default: 1)"),
            OpenApiParameter(name="page_size", type=int, required=False, location=OpenApiParameter.QUERY,
                             description="Page size (default: 20, max: 100)"),
        ],
        responses={
            200: OpenApiResponse(
                description="Success (page 1: full payload; page > 1: chats only)",
                response=inline_serializer(
                    name="PublicConnectResponse",
                    fields={
                        "agent": AgentSerializer(required=False),
                        "chats": ChatSerializer(many=True),
                        "pagination": inline_serializer(
                            name="Pagination",
                            fields={
                                "page":         drf_s.IntegerField(),
                                "page_size":    drf_s.IntegerField(),
                                "num_pages":    drf_s.IntegerField(),
                                "count":        drf_s.IntegerField(),
                                "has_next":     drf_s.BooleanField(),
                                "has_previous": drf_s.BooleanField(),
                                "next_page":    drf_s.IntegerField(allow_null=True),
                                "prev_page":    drf_s.IntegerField(allow_null=True),
                            },
                            required=False,
                        ),
                    },
                ),
                examples=[
                    OpenApiExample(
                        "Page 1 (full)",
                        value={
                            "agent": {
                                "bot_id": "7f22f22e-0b67-442c-97db-82e2e8f48a55",
                                "name": "Support Bot",
                                "avatar": {
                                    "datafile": "https://cdn.example.com/.../avatar.glb",
                                    "frameworkfile": "https://cdn.example.com/.../framework.js",
                                    "wasmfile": "https://cdn.example.com/.../runtime.wasm"
                                },
                                "appearance": {
                                    "selected_thumbnail": "https://cdn.example.com/.../thumb.png",
                                    "header_bg": {"mode": "solid", "solid": "#000000"},
                                    "header_text": "#ffffff",
                                    "agent_bubble": "#eeeeee",
                                    "user_bubble": "#dddddd",
                                    "agent_text": "#111111",
                                    "user_text": "#222222",
                                    "toggles": {"attachment": True, "brandinglogo": True, "minimizeview": True, "showemoji": True}
                                }
                            },
                            "chats": [
                                {
                                    "id": 101,
                                    "query": "Hello, what can you do?",
                                    "answer": "I can help you search, summarize, and answer questions.",
                                    "meta": {},
                                    "created_at": "2025-09-20T10:10:10Z"
                                }
                            ],
                            "pagination": {
                                "page": 1,
                                "page_size": 20,
                                "num_pages": 5,
                                "count": 100,
                                "has_next": True,
                                "has_previous": False,
                                "next_page": 2,
                                "prev_page": None
                            }
                        },
                    ),
                    OpenApiExample(
                        "Page > 1 (chats only)",
                        value={
                            "chats": [
                                {"id": 21, "query": "...", "answer": "...", "meta": {}, "created_at": "2025-09-19T10:10:10Z"}
                            ]
                        },
                    ),
                ],
            ),
            400: OpenApiResponse(description="Missing required parameters"),
            403: OpenApiResponse(description="Origin/IP not whitelisted"),
            404: OpenApiResponse(description="Agent not found or inactive"),
        },
    )
    def get(self, request, *args, **kwargs):
        bot_id = request.query_params.get("bot_id")
        visitor_id = request.query_params.get("visitor_id")

        # parse pagination params safely
        try:
            page = int(request.query_params.get("page", 1))
        except (TypeError, ValueError):
            page = 1
        try:
            page_size = int(request.query_params.get("page_size", 20))
        except (TypeError, ValueError):
            page_size = 20
        page_size = max(1, min(page_size, 100))  # clamp [1,100]

        if not bot_id or not visitor_id:
            return Response({"detail": "bot_id and visitor_id are required."}, status=status.HTTP_400_BAD_REQUEST)

        # Agent lookup (cached)
        agent = get_agent(bot_id)
        if not agent:
            raise Http404("Agent not found")

        # Chat queryset (newest first)
        chats_qs = (
            Chat.objects
            .filter(agent=agent, visitor_id=visitor_id)
            .order_by("-created_at")
            .only("id", "query", "answer", "meta", "created_at")
        )

        # Paginate
        paginator = Paginator(chats_qs, page_size)
        page_obj = paginator.get_page(page)
        chats_data = ChatSerializer(page_obj.object_list, many=True, context={"request": request}).data

        # Page > 1: return chats only
        if page_obj.number > 1:
            return Response({"chats": chats_data}, status=status.HTTP_200_OK)

        # Page 1: full payload
        payload = {
            "agent": AgentSerializer(agent, context={"request": request}).data,
            "chats": chats_data,
            "pagination": {
                "page": page_obj.number,
                "page_size": page_size,
                "num_pages": paginator.num_pages,
                "count": paginator.count,
                "has_next": page_obj.has_next(),
                "has_previous": page_obj.has_previous(),
                "next_page": page_obj.next_page_number() if page_obj.has_next() else None,
                "prev_page": page_obj.previous_page_number() if page_obj.has_previous() else None,
            },
        }
        return Response(payload, status=status.HTTP_200_OK)


# ---------------------------------------------------------------------
# Private: Dashboard (Session auth, read-only) using DashboardSerializer
# ---------------------------------------------------------------------
class DashboardView(APIView):
    """
    Authenticated, read-only dashboard endpoint.
    Aggregates Agents/Avatars/Chats/Subscription + basic user info.
    """
    authentication_classes = [SessionAuthentication]
    permission_classes = [IsAuthenticated]
    http_method_names = ["get"]

    @extend_schema(
        tags=["Dashboard"],
        summary="Fetch dashboard data (private)",
        description="Aggregated dashboard data for the authenticated user within [start, end].",
        parameters=[
            OpenApiParameter(
                name="start", required=False, type=str, location=OpenApiParameter.QUERY,
                description="Start datetime (ISO 8601) or date (YYYY-MM-DD). Defaults to now-30d."
            ),
            OpenApiParameter(
                name="end", required=False, type=str, location=OpenApiParameter.QUERY,
                description="End datetime (ISO 8601) or date (YYYY-MM-DD). Defaults to now."
            ),
        ],
        responses={
            200: OpenApiResponse(description="Dashboard payload", response=DashboardSerializer),
            400: OpenApiResponse(description="Invalid time range"),
            401: OpenApiResponse(description="Authentication required"),
        },
    )
    def get(self, request, *args, **kwargs):
        now = timezone.now()
        start = _parse_dt(request.query_params.get("start"), now - timedelta(days=30))
        end = _parse_dt(request.query_params.get("end"), now)

        if start > end:
            return Response({"detail": "start must be <= end"}, status=status.HTTP_400_BAD_REQUEST)

        raw = get_dashboard_data(user_id=request.user.id, start=start, end=end)
        ser = DashboardSerializer(data={"dashboard_data": raw})
        ser.is_valid(raise_exception=True)
        return Response(ser.validated_data, status=status.HTTP_200_OK)


# ---------------------------------------------------------------------
# CSRF Token Endpoint (CSRF only) — for SPA initializing session
# ---------------------------------------------------------------------
@extend_schema(
    tags=["Auth"],
    summary="Get CSRF token",
    description="Returns a CSRF token for the current session.",
    responses={200: OpenApiResponse(description="CSRF token returned")},
)
def get_csrf_token(request):
    return JsonResponse({"csrftoken": get_token(request)})


# ---------------------------------------------------------------------
# Simple test page (non-API)
# ---------------------------------------------------------------------
@login_required
@verified_email_required
def test(request):
    return render(request, "test.html", {"user": request.user})


# ---------------------------------------------------------------------
# Notifications
# ---------------------------------------------------------------------
@extend_schema(tags=["Notifications"])
class NotificationViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    """
    List your notifications, mark single/all as seen, get unseen count.
    """
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = NotificationSerializer
    queryset = Notification.objects.all()
    filter_backends = [filters.OrderingFilter]
    ordering_fields = ["created_at", "id", "level", "seen"]
    ordering = ["-created_at"]  # default newest first

    def get_queryset(self) -> QuerySet[Notification]:
        user = self.request.user
        qs = (
            super()
            .get_queryset()
            .filter(user=user)
            .only("id", "user", "key", "title", "body", "level", "channels", "data", "seen", "created_at")
        )

        seen = self.request.query_params.get("seen")
        if seen in {"true", "false"}:
            qs = qs.filter(seen=(seen == "true"))
        return qs

    @extend_schema(
        parameters=[OpenApiParameter(name="seen", location=OpenApiParameter.QUERY, description="Filter by seen=true|false")],
        responses=OpenApiResponse(response=NotificationSerializer(many=True), description="Notification list"),
    )
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)

    @extend_schema(
        description="Mark a single notification as seen and return the updated object.",
        responses={200: NotificationSerializer, 404: OpenApiResponse(description="Not found")},
    )
    @decorators.action(detail=True, methods=["post"])
    def mark_seen(self, request, pk=None):
        n = self.get_queryset().filter(pk=pk).first()
        if not n:
            return response.Response({"detail": "Not found"}, status=status.HTTP_404_NOT_FOUND)
        if not n.seen:
            n.seen = True
            n.save(update_fields=["seen"])
        return response.Response(self.get_serializer(n).data)

    @extend_schema(
        description="Mark all of your unseen notifications as seen.",
        responses={200: OpenApiResponse(description="Count of rows updated")},
    )
    @decorators.action(detail=False, methods=["post"])
    def mark_all_seen(self, request):
        qs = self.get_queryset().filter(seen=False)
        updated = qs.update(seen=True)
        return response.Response({"updated": updated})

    @extend_schema(
        description="Get the count of unseen notifications.",
        responses={200: OpenApiResponse(description="Unseen count JSON")},
    )
    @decorators.action(detail=False, methods=["get"])
    def unseen_count(self, request):
        count = self.get_queryset().filter(seen=False).count()
        return response.Response({"unseen": count})
