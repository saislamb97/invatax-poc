from __future__ import annotations
import re, zipfile
from io import BytesIO
from django.db.models import QuerySet
from django.http import HttpResponse, FileResponse
from django.shortcuts import render
from rest_framework.generics import RetrieveAPIView, GenericAPIView
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.exceptions import ValidationError, NotFound, PermissionDenied
from drf_spectacular.utils import extend_schema, OpenApiParameter, OpenApiExample

from agent.models import Agent
from user.models import ApiUser
from memory.models import Visitor, Chat
from api.serializers import AgentSerializer, ApiUserSerializer, VisitorSerializer
from api.permissions import HasValidAPIKeyAndAllowedOrigin
from api.ip_utils import get_client_ip, get_origin_host, get_active_client  # your utils module
from api.pdf import render_visitor_pdf, render_chat_pdf

THREAD_ID_PATTERN = re.compile(r"^user_[0-9a-f]{16}$")
def is_valid_thread_id(value: str | None) -> bool:
    return bool(value and THREAD_ID_PATTERN.fullmatch(value))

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
    parameters=[OpenApiParameter(
        name="bot_id", location=OpenApiParameter.PATH,
        description="Agent bot_id (UUID).", required=True,
        type={"type": "string", "format": "uuid"},
    )],
    responses={200: AgentSerializer},
)
class AgentView(RetrieveAPIView):
    queryset = Agent.objects.select_related("avatar")
    serializer_class = AgentSerializer
    permission_classes = [HasValidAPIKeyAndAllowedOrigin]
    lookup_field = "bot_id"

    def retrieve(self, request, *args, **kwargs):
        instance = self.get_object()
        data = self.get_serializer(instance, context=self.get_serializer_context()).data
        return Response({"status": "success", "message": "ok", "data": data}, status=200)

# ==========================================================
# 1) VisitorCreateView — create NEW Visitor
# ==========================================================
@extend_schema(
    summary="Create a new Visitor for an external user + agent",
    description=("Always creates a NEW Visitor. Creates ApiUser if missing. Returns the new Visitor."),
    request={"application/json": {"type": "object", "properties": {
        "external_user_id": {"type": "string"},
        "bot_id": {"type": "string", "format": "uuid"},
    }, "required": ["external_user_id", "bot_id"]}},
    examples=[OpenApiExample("Create Visitor",
        value={"external_user_id": "partner_user_42","bot_id": "6a97a3c4-5d25-47a8-bb31-b6f35c98e6b7"})],
    responses={200: VisitorSerializer},
)
class VisitorCreateView(GenericAPIView):
    serializer_class = VisitorSerializer
    permission_classes = [HasValidAPIKeyAndAllowedOrigin]

    def post(self, request, *args, **kwargs):
        external_user_id = (request.data.get("external_user_id") or "").strip()
        bot_id = request.data.get("bot_id")
        if not external_user_id or not bot_id:
            raise ValidationError("'external_user_id' and 'bot_id' are required.")

        client, err = get_active_client(request)
        if not client:
            raise ValidationError(err or "Invalid or inactive API key.")

        try:
            agent = Agent.objects.select_related("user").get(bot_id=bot_id)
        except Agent.DoesNotExist:
            raise NotFound("Agent not found.")
        if agent.user_id != client.user_id:
            raise PermissionDenied("This agent does not belong to your API key.")

        api_user, _ = ApiUser.objects.get_or_create(api_client=client, external_user_id=external_user_id)

        visitor = Visitor.objects.create(
            user=agent.user,
            agent=agent,
            api_user=api_user,
            ip_address=get_client_ip(request),
            origin=get_origin_host(request) or "",
        )

        data = self.get_serializer(visitor, context=self.get_serializer_context()).data
        return Response({"status": "success", "message": "ok", "data": data}, status=200)

# ==========================================================
# 2) VisitorListView — list Visitors (ApiUser + Agent)
# ==========================================================
@extend_schema(
    summary="List Visitors for an external user (scoped to a bot_id)",
    description="Paginated list of Visitors for (ApiUser, Agent).",
    parameters=[
        OpenApiParameter(name="external_user_id", location=OpenApiParameter.QUERY, required=True, type=str),
        OpenApiParameter(name="bot_id", location=OpenApiParameter.QUERY, required=True, type={"type": "string", "format": "uuid"}),
        OpenApiParameter(name="page", location=OpenApiParameter.QUERY, required=False, type=int),
        OpenApiParameter(name="page_size", location=OpenApiParameter.QUERY, required=False, type=int),
    ],
    responses={200: VisitorSerializer(many=True)},
)
class VisitorListView(GenericAPIView):
    serializer_class = VisitorSerializer
    permission_classes = [HasValidAPIKeyAndAllowedOrigin]
    pagination_class = DefaultPagination

    def get(self, request, *args, **kwargs):
        external_user_id = (request.query_params.get("external_user_id") or "").strip()
        bot_id = request.query_params.get("bot_id")
        if not external_user_id or not bot_id:
            raise ValidationError("'external_user_id' and 'bot_id' are required.")

        client, err = get_active_client(request)
        if not client:
            raise ValidationError(err or "Invalid or inactive API key.")

        try:
            agent = Agent.objects.only("id", "user_id").get(bot_id=bot_id)
        except Agent.DoesNotExist:
            raise NotFound("Agent not found.")
        if agent.user_id != client.user_id:
            raise PermissionDenied("This agent does not belong to your API key.")

        try:
            api_user = ApiUser.objects.get(api_client=client, external_user_id=external_user_id)
        except ApiUser.DoesNotExist:
            paginator = self.pagination_class()
            page = paginator.paginate_queryset([], request)
            return paginator.get_paginated_response(page)

        qs = api_user.visitors.filter(agent=agent).order_by("-created_at")
        paginator = self.pagination_class()
        page = paginator.paginate_queryset(qs, request)
        data = VisitorSerializer(page, many=True, context=self.get_serializer_context()).data
        return paginator.get_paginated_response(data)

# ==========================================================
# 3) VisitorView — detail by thread_id with paginated Chats
# ==========================================================
@extend_schema(
    summary="Get Visitor (by thread_id) with paginated Chats",
    description="Return a Visitor identified by thread_id, including paginated chats.",
    parameters=[
        OpenApiParameter(name="thread_id", location=OpenApiParameter.PATH, required=True, type=str),
        OpenApiParameter(name="page", location=OpenApiParameter.QUERY, required=False, type=int),
        OpenApiParameter(name="page_size", location=OpenApiParameter.QUERY, required=False, type=int),
    ],
    responses={200: VisitorSerializer},
)
class VisitorView(RetrieveAPIView):
    serializer_class = VisitorSerializer
    permission_classes = [HasValidAPIKeyAndAllowedOrigin]
    pagination_class = DefaultPagination
    lookup_field = "thread_id"

    def get_queryset(self) -> QuerySet[Visitor]:
        return Visitor.objects.select_related("agent", "api_user", "api_user__api_client")

    def retrieve(self, request, *args, **kwargs):
        visitor = self.get_object()
        if not is_valid_thread_id(visitor.thread_id):
            raise ValidationError("Invalid thread_id format.")

        # Tenant check: agent user must match API client's user
        client, err = get_active_client(request)
        if not client:
            raise ValidationError(err or "Invalid or inactive API key.")
        if visitor.agent.user_id != client.user_id:
            raise PermissionDenied("This visitor does not belong to your API key.")

        chats_qs = visitor.chats.order_by("-created_at")
        paginator = self.pagination_class()
        chats_page = paginator.paginate_queryset(chats_qs, request)
        data = self.get_serializer(visitor, context={"chats_page": chats_page, **self.get_serializer_context()}).data
        return paginator.get_paginated_response(data)

# ==========================================================
# 4) ExportChatsView — PDFs & ZIPs
# ==========================================================
@extend_schema(
    summary="Export chats as PDF / ZIP",
    description=(
        "Provide **one** of the following with `bot_id`:\n"
        "- `thread_id` → single Visitor PDF\n"
        "- `external_user_id` → ZIP of PDFs (one per Visitor for that ApiUser + Agent)\n"
        "- `chat_id` → single Chat PDF\n\n"
        "All responses are attachments."
    ),
    parameters=[
        OpenApiParameter(name="bot_id", location=OpenApiParameter.QUERY, required=True, type={"type":"string","format":"uuid"}),
        OpenApiParameter(name="thread_id", location=OpenApiParameter.QUERY, required=False, type=str),
        OpenApiParameter(name="external_user_id", location=OpenApiParameter.QUERY, required=False, type=str),
        OpenApiParameter(name="chat_id", location=OpenApiParameter.QUERY, required=False, type=int),
    ],
    responses={200: None},
)
class ExportChatsView(GenericAPIView):
    """
    GET with bot_id + exactly one of: thread_id | external_user_id | chat_id.
    Returns PDF (single) or ZIP (multiple PDFs).
    """
    permission_classes = [HasValidAPIKeyAndAllowedOrigin]

    def get(self, request, *args, **kwargs):
        bot_id = request.query_params.get("bot_id")
        thread_id = request.query_params.get("thread_id")
        external_user_id = request.query_params.get("external_user_id")
        chat_id = request.query_params.get("chat_id")

        provided = [p for p in [thread_id, external_user_id, chat_id] if p]
        if not bot_id or len(provided) != 1:
            raise ValidationError("Provide 'bot_id' and exactly one of: 'thread_id', 'external_user_id', or 'chat_id'.")

        client, err = get_active_client(request)
        if not client:
            raise ValidationError(err or "Invalid or inactive API key.")

        # Fetch + tenant check
        try:
            agent = Agent.objects.select_related("user").get(bot_id=bot_id)
        except Agent.DoesNotExist:
            raise NotFound("Agent not found.")
        if agent.user_id != client.user_id:
            raise PermissionDenied("This agent does not belong to your API key.")

        # CASE A: thread_id → single Visitor PDF
        if thread_id:
            if not is_valid_thread_id(thread_id):
                raise ValidationError("Invalid thread_id format.")
            try:
                visitor = Visitor.objects.select_related("api_user", "api_user__api_client", "agent").get(
                    agent=agent, thread_id=thread_id
                )
            except Visitor.DoesNotExist:
                raise NotFound("Visitor not found.")
            chats = visitor.chats.order_by("created_at").all()
            api_user = visitor.api_user
            pdf_bytes = render_visitor_pdf(agent, api_user, visitor, chats)
            filename = f"visitor_{visitor.thread_id}.pdf"
            return _pdf_response(pdf_bytes, filename)

        # CASE B: external_user_id → ZIP (one PDF per Visitor)
        if external_user_id:
            try:
                api_user = ApiUser.objects.get(api_client=client, external_user_id=external_user_id)
            except ApiUser.DoesNotExist:
                raise NotFound("ApiUser not found for this API key and external_user_id.")

            visitors = api_user.visitors.filter(agent=agent).order_by("created_at")
            if not visitors.exists():
                raise NotFound("No visitors for this external_user_id and agent.")

            mem_zip = BytesIO()
            with zipfile.ZipFile(mem_zip, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
                for v in visitors:
                    chats = v.chats.order_by("created_at").all()
                    pdf_bytes = render_visitor_pdf(agent, api_user, v, chats)
                    zf.writestr(f"visitor_{v.thread_id}.pdf", pdf_bytes)
            mem_zip.seek(0)
            fname = f"{external_user_id}_{bot_id}_visitors.zip"
            resp = HttpResponse(mem_zip.getvalue(), content_type="application/zip")
            resp["Content-Disposition"] = f'attachment; filename="{fname}"'
            return resp

        # CASE C: chat_id → single Chat PDF
        if chat_id:
            try:
                chat = Chat.objects.select_related("visitor", "visitor__agent", "visitor__api_user", "visitor__api_user__api_client").get(
                    id=chat_id, visitor__agent=agent
                )
            except Chat.DoesNotExist:
                raise NotFound("Chat not found for this agent.")
            visitor = chat.visitor
            api_user = visitor.api_user if visitor else None
            pdf_bytes = render_chat_pdf(agent, api_user, visitor, chat)
            filename = f"chat_{chat.id}.pdf"
            return _pdf_response(pdf_bytes, filename)

        # Should never reach
        raise ValidationError("Unsupported export mode.")

def _pdf_response(pdf_bytes: bytes, filename: str) -> HttpResponse:
    resp = HttpResponse(pdf_bytes, content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename="{filename}"'
    resp["Content-Length"] = str(len(pdf_bytes))
    return resp

# Simple dev test endpoint
def testView(request):
    return render(request, "test.html", {"user": request.user})
