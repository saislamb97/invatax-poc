# api/filters.py
from __future__ import annotations
import django_filters as df

from agent.models import Voice, Avatar, Agent
from memory.models import Visitor, Chat, Knowledge, Document


# ---------- Voice ----------
class VoiceFilter(df.FilterSet):
    name = df.CharFilter(field_name="name", lookup_expr="icontains")
    service = df.CharFilter(field_name="service")
    gender = df.CharFilter(field_name="gender")

    class Meta:
        model = Voice
        fields = ["name", "service", "gender"]


# ---------- Avatar ----------
class AvatarFilter(df.FilterSet):
    name = df.CharFilter(field_name="name", lookup_expr="icontains")
    gender = df.CharFilter(field_name="gender")
    category = df.CharFilter(field_name="category")

    class Meta:
        model = Avatar
        fields = ["name", "gender", "category"]


# ---------- Agent ----------
class AgentFilter(df.FilterSet):
    bot_id = df.UUIDFilter(field_name="bot_id")
    is_active = df.BooleanFilter(field_name="is_active")
    name = df.CharFilter(field_name="name", lookup_expr="icontains")
    company = df.CharFilter(field_name="company", lookup_expr="icontains")

    class Meta:
        model = Agent
        fields = ["bot_id", "is_active", "name", "company"]


# ---------- Visitor ----------
class VisitorFilter(df.FilterSet):
    thread_id = df.CharFilter(field_name="thread_id")
    bot_id = df.UUIDFilter(field_name="agent__bot_id")
    external_user_id = df.CharFilter(field_name="api_user__external_user_id")

    class Meta:
        model = Visitor
        fields = ["thread_id", "bot_id", "external_user_id"]


# ---------- Chat ----------
class ChatFilter(df.FilterSet):
    thread_id = df.CharFilter(field_name="visitor__thread_id")
    bot_id = df.UUIDFilter(field_name="visitor__agent__bot_id")

    class Meta:
        model = Chat
        fields = ["thread_id", "bot_id"]


# ---------- Knowledge ----------
class KnowledgeFilter(df.FilterSet):
    bot_id = df.UUIDFilter(field_name="agent__bot_id")
    title = df.CharFilter(field_name="title", lookup_expr="icontains")
    mime_type = df.CharFilter(field_name="mime_type", lookup_expr="icontains")
    status = df.CharFilter(field_name="status")

    class Meta:
        model = Knowledge
        fields = ["bot_id", "title", "mime_type", "status"]


# ---------- Document ----------
class DocumentFilter(df.FilterSet):
    thread_id = df.CharFilter(field_name="visitor__thread_id")
    title = df.CharFilter(field_name="title", lookup_expr="icontains")
    index_status = df.ChoiceFilter(field_name="index_status", choices=Document.IndexStatus.choices)
    sha256 = df.CharFilter(field_name="sha256")

    class Meta:
        model = Document
        fields = ["thread_id", "title", "index_status", "sha256"]
