from __future__ import annotations
from typing import List
from rest_framework import serializers
from drf_spectacular.utils import extend_schema_field

from agent.models import Agent, Avatar
from memory.models import Chat, Visitor, ApiUser


# ==========================================================
# Avatar
# ==========================================================
class AvatarSerializer(serializers.ModelSerializer):
    class Meta:
        model = Avatar
        fields = ("datafile", "frameworkfile", "wasmfile")
        read_only_fields = fields


# ==========================================================
# Chat
# ==========================================================
class ChatSerializer(serializers.ModelSerializer):
    class Meta:
        model = Chat
        fields = ("id", "query", "answer", "meta", "created_at")
        read_only_fields = fields


# ==========================================================
# Visitor
# ==========================================================
class VisitorSerializer(serializers.ModelSerializer):
    chats = serializers.SerializerMethodField()

    class Meta:
        model = Visitor
        fields = ("thread_id", "created_at", "chats")
        read_only_fields = fields

    @extend_schema_field(ChatSerializer(many=True))
    def get_chats(self, obj) -> List[dict]:
        """Return the (already paginated) list of chats for this visitor."""
        chats_page = self.context.get("chats_page")
        if chats_page:
            return ChatSerializer(chats_page, many=True, context=self.context).data
        return []


# ==========================================================
# Agent
# ==========================================================
class AgentSerializer(serializers.ModelSerializer):
    avatar = AvatarSerializer(read_only=True)

    class Meta:
        model = Agent
        fields = ("bot_id", "name", "thumbnail", "avatar")
        read_only_fields = fields


# ==========================================================
# ApiUser (read-only unified serializer)
# ==========================================================
class ApiUserSerializer(serializers.ModelSerializer):
    visitors = serializers.SerializerMethodField()

    class Meta:
        model = ApiUser
        fields = ("external_user_id", "created_at", "visitors")
        read_only_fields = fields

    @extend_schema_field(VisitorSerializer(many=True))
    def get_visitors(self, obj) -> List[dict]:
        """Return the (already paginated) list of visitors for this API user."""
        visitors_page = self.context.get("visitors_page")
        if visitors_page:
            return VisitorSerializer(visitors_page, many=True, context=self.context).data
        return []
