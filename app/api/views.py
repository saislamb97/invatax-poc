from __future__ import annotations
import re, zipfile
from io import BytesIO

from django.http import HttpResponse
from django.shortcuts import render

from rest_framework import status
from rest_framework.response import Response
from rest_framework.viewsets import ModelViewSet
from rest_framework.exceptions import ValidationError, NotFound, PermissionDenied
from rest_framework.decorators import action
from rest_framework.filters import SearchFilter, OrderingFilter
from django_filters.rest_framework import DjangoFilterBackend

from drf_spectacular.utils import extend_schema, extend_schema_view, OpenApiParameter

from agent.models import Voice, Avatar, Agent
from memory.models import Visitor, Chat, Knowledge, Document
from user.models import ApiUser

from api.permissions import HasValidAPIKeyAndAllowedOrigin
from api.mixins import TenantScopedQuerysetMixin
from api.filters import (
    VoiceFilter, AvatarFilter, AgentFilter, VisitorFilter,
    ChatFilter, KnowledgeFilter, DocumentFilter
)
from api.serializers import (
    VoiceReadSerializer, VoiceWriteSerializer,
    AvatarReadSerializer, AvatarWriteSerializer,
    AgentReadSerializer, AgentWriteSerializer,
    ApiUserReadSerializer, ApiUserWriteSerializer,
    VisitorReadSerializer, VisitorWriteSerializer,
    ChatReadSerializer, ChatWriteSerializer,
    KnowledgeReadSerializer, KnowledgeWriteSerializer,
    DocumentReadSerializer, DocumentWriteSerializer,
)
from api.utils import get_client_ip, get_origin_host, get_active_auth
from core.pdf import render_visitor_pdf, render_chat_pdf


# ==========================================================
# Return READ serializer on write
# ==========================================================
class ReturnReadOnWriteMixin:
    read_serializer_class = None
    write_serializer_class = None

    def get_serializer_class(self):
        if getattr(self, "action", None) in ("create", "update", "partial_update"):
            return self.write_serializer_class or super().get_serializer_class()
        return self.read_serializer_class or super().get_serializer_class()

    def _serialize_read(self, instance):
        serializer = self.read_serializer_class(instance, context=self.get_serializer_context())
        return serializer.data

    def perform_create(self, serializer):
        serializer.save()

    def perform_update(self, serializer):
        serializer.save()

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        instance = serializer.instance
        headers = self.get_success_headers(serializer.data)
        return Response(self._serialize_read(instance), status=status.HTTP_201_CREATED, headers=headers)

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        instance = serializer.instance
        return Response(self._serialize_read(instance), status=status.HTTP_200_OK)

    def partial_update(self, request, *args, **kwargs):
        kwargs["partial"] = True
        return self.update(request, *args, **kwargs)


# ==========================================================
# Swagger shared params
# ==========================================================
USER_SCOPE_PARAMS = [
    OpenApiParameter(
        name="user_id",
        location=OpenApiParameter.QUERY,
        required=False,
        description="Admin-only: scope to user id",
    ),
]


# ==========================================================
# Voices
# ==========================================================
@extend_schema_view(
    list=extend_schema(summary="List voices"),
    retrieve=extend_schema(summary="Retrieve a voice"),
    create=extend_schema(summary="Create a voice (preview_b64 supported)"),
    update=extend_schema(summary="Update a voice (preview_b64 supported)"),
    partial_update=extend_schema(summary="Partially update a voice"),
    destroy=extend_schema(summary="Delete a voice"),
)
@extend_schema(tags=["Voice"])
class VoiceViewSet(ReturnReadOnWriteMixin, ModelViewSet):
    queryset = Voice.objects.all().order_by("created_at", "pk")
    permission_classes = [HasValidAPIKeyAndAllowedOrigin]
    filterset_class = VoiceFilter
    search_fields = ["name", "service", "gender"]
    ordering_fields = ["created_at", "name"]
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]

    read_serializer_class = VoiceReadSerializer
    write_serializer_class = VoiceWriteSerializer


# ==========================================================
# Avatars
# ==========================================================
@extend_schema_view(
    list=extend_schema(summary="List avatars"),
    retrieve=extend_schema(summary="Retrieve an avatar"),
    create=extend_schema(summary="Create an avatar (supports *_b64 uploads)"),
    update=extend_schema(summary="Update an avatar (supports *_b64 uploads)"),
    partial_update=extend_schema(summary="Partially update an avatar"),
    destroy=extend_schema(summary="Delete an avatar"),
)
@extend_schema(tags=["Avatar"])
class AvatarViewSet(ReturnReadOnWriteMixin, ModelViewSet):
    queryset = Avatar.objects.all()
    permission_classes = [HasValidAPIKeyAndAllowedOrigin]
    filterset_class = AvatarFilter
    search_fields = ["name", "gender", "category"]
    ordering_fields = ["created_at", "name"]
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]

    read_serializer_class = AvatarReadSerializer
    write_serializer_class = AvatarWriteSerializer


# ==========================================================
# Agents
# ==========================================================
@extend_schema_view(
    list=extend_schema(summary="List agents", parameters=USER_SCOPE_PARAMS),
    retrieve=extend_schema(summary="Retrieve an agent by bot_id"),
    create=extend_schema(summary="Create an agent (thumbnail_b64 supported)"),
    update=extend_schema(summary="Update an agent (thumbnail_b64 supported)"),
    partial_update=extend_schema(summary="Partially update an agent"),
    destroy=extend_schema(summary="Delete an agent"),
)
@extend_schema(tags=["Agent"])
class AgentViewSet(ReturnReadOnWriteMixin, TenantScopedQuerysetMixin, ModelViewSet):
    lookup_field = "bot_id"
    lookup_value_regex = r"[0-9a-fA-F-]{36}"

    queryset = Agent.objects.select_related("user", "voice", "avatar").all()
    permission_classes = [HasValidAPIKeyAndAllowedOrigin]
    filterset_class = AgentFilter
    search_fields = ["name", "company", "voice__name", "avatar__name"]
    ordering_fields = ["created_at", "updated_at", "name", "is_active"]
    user_lookup_field = "user"
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]

    read_serializer_class = AgentReadSerializer
    write_serializer_class = AgentWriteSerializer

    def get_queryset(self):
        return self.scope_to_tenant(super().get_queryset())

    def perform_create(self, serializer):
        user = self._resolve_auth_user()
        if not user:
            raise ValidationError("API key is not linked to a valid user.")
        serializer.save(user=user)


# ==========================================================
# ApiUsers (scoped by ApiAuth from API key)
# ==========================================================
@extend_schema_view(
    list=extend_schema(summary="List API Users"),
    retrieve=extend_schema(summary="Retrieve an API User"),
    create=extend_schema(summary="Create an API User (api_auth from API key)"),
    update=extend_schema(summary="Update an API User"),
    partial_update=extend_schema(summary="Partially update an API User"),
    destroy=extend_schema(summary="Delete an API User"),
)
@extend_schema(tags=["ApiUser"])
class ApiUserViewSet(ReturnReadOnWriteMixin, ModelViewSet):
    permission_classes = [HasValidAPIKeyAndAllowedOrigin]
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ["external_user_id", "is_active"]
    search_fields = ["external_user_id"]
    ordering_fields = ["created_at", "updated_at"]

    read_serializer_class = ApiUserReadSerializer
    write_serializer_class = ApiUserWriteSerializer

    def get_queryset(self):
        api_auth, err = get_active_auth(self.request)
        if not api_auth:
            raise ValidationError(err or "Invalid or inactive API key.")
        return ApiUser.objects.filter(api_auth=api_auth).order_by("-created_at")

    def perform_create(self, serializer):
        api_auth, err = get_active_auth(self.request)
        if not api_auth:
            raise ValidationError(err or "Invalid or inactive API key.")
        serializer.save(api_auth=api_auth)


# ==========================================================
# Visitors
# ==========================================================
@extend_schema_view(
    list=extend_schema(summary="List visitors", parameters=USER_SCOPE_PARAMS),
    retrieve=extend_schema(summary="Retrieve a visitor by thread_id"),
    create=extend_schema(summary="Create a visitor (bot_id + optional external_user_id)"),
    update=extend_schema(summary="Update visitor (switch to another bot_id, optional)"),
    partial_update=extend_schema(summary="Partially update visitor"),
    destroy=extend_schema(summary="Delete visitor"),
)
@extend_schema(tags=["Visitor"])
class VisitorViewSet(ReturnReadOnWriteMixin, TenantScopedQuerysetMixin, ModelViewSet):
    lookup_field = "thread_id"
    queryset = Visitor.objects.select_related("agent", "api_user", "api_user__api_auth")
    permission_classes = [HasValidAPIKeyAndAllowedOrigin]
    filterset_class = VisitorFilter
    search_fields = ["thread_id", "agent__name", "agent__bot_id"]
    ordering_fields = ["created_at"]
    user_lookup_field = "user"
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]

    read_serializer_class = VisitorReadSerializer
    write_serializer_class = VisitorWriteSerializer

    def get_queryset(self):
        return self.scope_to_tenant(super().get_queryset())

    def perform_create(self, serializer):
        # Resolve tenant + agent from bot_id; link ApiUser if provided
        api_auth, err = get_active_auth(self.request)
        if not api_auth:
            raise ValidationError(err or "Invalid or inactive API key.")
        bot_id = serializer.validated_data.get("bot_id")
        external_user_id = (serializer.validated_data.get("external_user_id") or "").strip()

        try:
            agent = Agent.objects.select_related("user").get(bot_id=bot_id)
        except Agent.DoesNotExist:
            raise NotFound("Agent not found.")
        # tenant check
        if agent.user_id != api_auth.user_id:
            raise PermissionDenied("This agent does not belong to your API key.")

        api_user = None
        if external_user_id:
            api_user, _ = ApiUser.objects.get_or_create(api_auth=api_auth, external_user_id=external_user_id)

        visitor = Visitor.objects.create(
            user=agent.user,
            agent=agent,
            api_user=api_user,
            ip_address=get_client_ip(self.request),
            origin=get_origin_host(self.request) or "",
        )
        serializer.instance = visitor  # so ReturnReadOnWriteMixin can serialize read form

    def perform_update(self, serializer):
        instance: Visitor = self.get_object()
        api_auth, err = get_active_auth(self.request)
        if not api_auth:
            raise ValidationError(err or "Invalid or inactive API key.")

        bot_id = serializer.validated_data.get("bot_id")
        external_user_id = serializer.validated_data.get("external_user_id")

        if bot_id:
            try:
                agent = Agent.objects.select_related("user").get(bot_id=bot_id)
            except Agent.DoesNotExist:
                raise NotFound("Agent not found.")
            if agent.user_id != api_auth.user_id:
                raise PermissionDenied("This agent does not belong to your API key.")
            instance.agent = agent
            instance.user = agent.user

        if external_user_id is not None:
            external_user_id = external_user_id.strip()
            if external_user_id == "":
                instance.api_user = None
            else:
                api_user, _ = ApiUser.objects.get_or_create(api_auth=api_auth, external_user_id=external_user_id)
                instance.api_user = api_user

        instance.save()
        serializer.instance = instance


# ==========================================================
# Chats + Export (export stays under Chat section)
# ==========================================================
THREAD_ID_PATTERN = re.compile(r"^user_[0-9a-f]{16}$")
def is_valid_thread_id(value: str | None) -> bool:
    return bool(value and THREAD_ID_PATTERN.fullmatch(value))

@extend_schema_view(
    list=extend_schema(summary="List chats", parameters=USER_SCOPE_PARAMS),
    retrieve=extend_schema(summary="Retrieve a chat"),
    create=extend_schema(summary="Create a chat (send thread_id)"),
    update=extend_schema(summary="Update a chat"),
    partial_update=extend_schema(summary="Partially update a chat"),
    destroy=extend_schema(summary="Delete a chat"),
)
@extend_schema(tags=["Chat"])
class ChatViewSet(ReturnReadOnWriteMixin, TenantScopedQuerysetMixin, ModelViewSet):
    queryset = Chat.objects.select_related("visitor", "visitor__agent", "visitor__agent__user")
    permission_classes = [HasValidAPIKeyAndAllowedOrigin]
    filterset_class = ChatFilter
    search_fields = ["query", "answer", "visitor__thread_id"]
    ordering_fields = ["created_at", "id"]
    user_lookup_field = "visitor__agent__user"
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]

    read_serializer_class = ChatReadSerializer
    write_serializer_class = ChatWriteSerializer

    def get_queryset(self):
        return self.scope_to_tenant(super().get_queryset())

    # ---------- Export (merged here) ----------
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
        tags=["Chat"],
    )
    @action(detail=False, methods=["get"], url_path="export")
    def export(self, request, *args, **kwargs):
        from user.models import ApiUser as ApiUserModel

        bot_id = request.query_params.get("bot_id")
        thread_id = request.query_params.get("thread_id")
        external_user_id = request.query_params.get("external_user_id")
        chat_id = request.query_params.get("chat_id")

        provided = [p for p in [thread_id, external_user_id, chat_id] if p]
        if not bot_id or len(provided) != 1:
            raise ValidationError("Provide 'bot_id' and exactly one of: 'thread_id', 'external_user_id', or 'chat_id'.")

        api_auth, err = get_active_auth(request)
        if not api_auth:
            raise ValidationError(err or "Invalid or inactive API key.")

        try:
            agent = Agent.objects.select_related("user").get(bot_id=bot_id)
        except Agent.DoesNotExist:
            raise NotFound("Agent not found.")
        if agent.user_id != api_auth.user_id:
            raise PermissionDenied("This agent does not belong to your API key.")

        # A) thread_id → single Visitor PDF
        if thread_id:
            if not is_valid_thread_id(thread_id):
                raise ValidationError("Invalid thread_id format.")
            try:
                visitor = Visitor.objects.select_related(
                    "api_user", "api_user__api_auth", "agent"
                ).get(agent=agent, thread_id=thread_id)
            except Visitor.DoesNotExist:
                raise NotFound("Visitor not found.")
            chats = visitor.chats.order_by("created_at").all()
            api_user = visitor.api_user
            pdf_bytes = render_visitor_pdf(agent, api_user, visitor, chats)
            filename = f"visitor_{visitor.thread_id}.pdf"
            return _pdf_response(pdf_bytes, filename)

        # B) external_user_id → ZIP of PDFs (one per Visitor)
        if external_user_id:
            try:
                api_user = ApiUserModel.objects.get(api_auth=api_auth, external_user_id=external_user_id)
            except ApiUserModel.DoesNotExist:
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

        # C) chat_id → single Chat PDF
        if chat_id:
            try:
                chat = Chat.objects.select_related(
                    "visitor", "visitor__agent", "visitor__api_user", "visitor__api_user__api_auth"
                ).get(id=chat_id, visitor__agent=agent)
            except Chat.DoesNotExist:
                raise NotFound("Chat not found for this agent.")
            visitor = chat.visitor
            api_user = visitor.api_user if visitor else None
            pdf_bytes = render_chat_pdf(agent, api_user, visitor, chat)
            filename = f"chat_{chat.id}.pdf"
            return _pdf_response(pdf_bytes, filename)

        raise ValidationError("Unsupported export mode.")


def _pdf_response(pdf_bytes: bytes, filename: str) -> HttpResponse:
    resp = HttpResponse(pdf_bytes, content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename="{filename}"'
    resp["Content-Length"] = str(len(pdf_bytes))
    return resp


# ==========================================================
# Knowledge
# ==========================================================
@extend_schema_view(
    list=extend_schema(summary="List knowledge", parameters=USER_SCOPE_PARAMS),
    retrieve=extend_schema(summary="Retrieve knowledge"),
    create=extend_schema(summary="Create knowledge (supports file_b64)"),
    update=extend_schema(summary="Update knowledge (supports file_b64)"),
    partial_update=extend_schema(summary="Partially update knowledge"),
    destroy=extend_schema(summary="Delete knowledge"),
)
@extend_schema(tags=["Knowledge"])
class KnowledgeViewSet(ReturnReadOnWriteMixin, TenantScopedQuerysetMixin, ModelViewSet):
    queryset = Knowledge.objects.select_related("user", "agent")
    permission_classes = [HasValidAPIKeyAndAllowedOrigin]
    filterset_class = KnowledgeFilter
    search_fields = ["title", "agent__name", "agent__bot_id"]
    ordering_fields = ["created_at", "updated_at", "status"]
    user_lookup_field = "user"
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]

    read_serializer_class = KnowledgeReadSerializer
    write_serializer_class = KnowledgeWriteSerializer

    def get_queryset(self):
        return self.scope_to_tenant(super().get_queryset())

    def perform_create(self, serializer):
        # User comes from selected agent in serializer.create; parity with pattern
        if not self._resolve_auth_user():
            raise ValidationError("API key is not linked to a valid user.")

# ==========================================================
# Documents
# ==========================================================
@extend_schema_view(
    list=extend_schema(summary="List documents", parameters=USER_SCOPE_PARAMS),
    retrieve=extend_schema(summary="Retrieve a document"),
    create=extend_schema(
        summary="Upload document (JSON: thread_id, title, file_b64)",
        description="Uploads a file to a visitor; extraction runs async via signals or task.",
    ),
    update=extend_schema(
        summary="Update document (optionally re-upload)",
        description="You may resend title+file_b64 to replace the file; you may switch visitor via thread_id.",
    ),
    partial_update=extend_schema(summary="Partially update document"),
    destroy=extend_schema(summary="Delete document"),
)
@extend_schema(tags=["Document"])
class DocumentViewSet(ReturnReadOnWriteMixin, TenantScopedQuerysetMixin, ModelViewSet):
    queryset = Document.objects.select_related("visitor", "visitor__agent", "visitor__agent__user")
    permission_classes = [HasValidAPIKeyAndAllowedOrigin]
    filterset_class = DocumentFilter
    search_fields = ["title", "visitor__thread_id", "normalized_name", "sha256"]
    ordering_fields = ["created_at", "updated_at", "index_status"]
    user_lookup_field = "visitor__agent__user"
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]

    read_serializer_class = DocumentReadSerializer
    write_serializer_class = DocumentWriteSerializer

    def get_queryset(self):
        return self.scope_to_tenant(super().get_queryset())

def testView(request):
    return render(request, "test.html", {})
