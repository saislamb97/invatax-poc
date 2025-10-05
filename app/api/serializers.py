from rest_framework import serializers
from agent.models import Agent, Avatar, AgentAppearance
from notify.models import Notification
from memory.models import Chat


# --- Avatar (assets only) ---
class AvatarSerializer(serializers.ModelSerializer):
    datafile = serializers.FileField(use_url=True, read_only=True)
    frameworkfile = serializers.FileField(use_url=True, read_only=True)
    wasmfile = serializers.FileField(use_url=True, read_only=True)

    class Meta:
        model = Avatar
        fields = ("datafile", "frameworkfile", "wasmfile")


# --- Agent appearance (media + theme + toggles) ---
class AgentAppearanceSerializer(serializers.ModelSerializer):
    class Meta:
        model = AgentAppearance
        fields = (
            "selected_thumbnail",
            "header_bg",
            "header_text",
            "agent_bubble",
            "user_bubble",
            "agent_text",
            "user_text",
            "toggles",
        )


# --- Agent (main) ---
class AgentSerializer(serializers.ModelSerializer):
    avatar = AvatarSerializer(read_only=True)
    # Return defaults if appearance row doesn't exist yet
    appearance = serializers.SerializerMethodField()

    class Meta:
        model = Agent
        fields = (
            "bot_id",
            "name",
            "avatar",
            "appearance",
        )

    def get_appearance(self, obj: Agent):
        ap = getattr(obj, "appearance", None)
        # If no row yet, synthesize one in-memory so API always returns an object
        if ap is None:
            ap = AgentAppearance(agent=obj)  # field defaults apply
        return AgentAppearanceSerializer(ap).data


# --- Chat history ---
class ChatSerializer(serializers.ModelSerializer):
    class Meta:
        model = Chat
        fields = ("id", "query", "answer", "meta", "created_at")
        read_only_fields = fields


# --- Dashboard wrapper ---
class DashboardSerializer(serializers.Serializer):
    dashboard_data = serializers.JSONField(allow_null=True, required=False)


# --- Notifications (read-only) ---
class NotificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Notification
        fields = [
            "id",
            "key",
            "title",
            "body",
            "level",
            "channels",
            "data",
            "seen",
            "created_at",
        ]
        read_only_fields = fields