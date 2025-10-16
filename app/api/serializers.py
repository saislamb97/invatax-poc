from rest_framework import serializers
from agent.models import Agent, Avatar
from memory.models import Chat, Visitor, ApiUser
from django.conf import settings


# ==========================================================
# Avatar
# ==========================================================
class AvatarSerializer(serializers.ModelSerializer):
    class Meta:
        model = Avatar
        fields = ("datafile", "frameworkfile", "wasmfile")
        read_only_fields = fields


# ==========================================================
# Agent
# ==========================================================
class AgentSerializer(serializers.ModelSerializer):
    avatar = AvatarSerializer(read_only=True)
    builder_js = serializers.SerializerMethodField()

    class Meta:
        model = Agent
        fields = ("bot_id", "name", "thumbnail", "avatar", "builder_js")
        read_only_fields = fields  # no trailing comma!

    def get_builder_js(self, obj):
        request = self.context.get("request")
        path = getattr(settings, "BUILDER_JS_URL", "/static/js/build.loader.js")
        return request.build_absolute_uri(path) if request else path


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

    def get_chats(self, obj):
        chats_page = self.context.get("chats_page")
        if chats_page:
            return ChatSerializer(chats_page, many=True, context=self.context).data
        return []


# ==========================================================
# ApiUser (read-only unified serializer)
# ==========================================================
class ApiUserSerializer(serializers.ModelSerializer):
    visitors = serializers.SerializerMethodField()

    class Meta:
        model = ApiUser
        fields = ("external_user_id", "created_at", "visitors")
        read_only_fields = fields

    def get_visitors(self, obj):
        visitors_page = self.context.get("visitors_page")
        if visitors_page:
            return VisitorSerializer(visitors_page, many=True, context=self.context).data
        return []
