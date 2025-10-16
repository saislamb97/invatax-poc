from django import forms
from django.contrib import admin, messages
from django.utils.html import format_html, mark_safe

from .models import Voice, Avatar, Agent
from engine.choices import AGENT_TOOL_CHOICES


# =========================
# Forms
# =========================
class AgentAdminForm(forms.ModelForm):
    # Render ArrayField[str] "tools" as checkboxes
    tools = forms.MultipleChoiceField(
        choices=AGENT_TOOL_CHOICES,
        required=False,
        widget=forms.CheckboxSelectMultiple,
        label="Tools",
        help_text="Select the tools this agent can use."
    )

    class Meta:
        model = Agent
        fields = "__all__"

    def clean_tools(self):
        data = self.cleaned_data.get("tools") or []
        return list(data)


# =========== VOICE ===========
@admin.register(Voice)
class VoiceAdmin(admin.ModelAdmin):
    list_display = ("name", "voice_id", "service", "gender", "preview_player", "created_at")
    search_fields = ("name", "voice_id")
    list_filter = ("service", "gender", "created_at")
    readonly_fields = ("created_at", "preview_player")
    fieldsets = (
        (None, {"fields": ("name", "voice_id", "service", "gender")}),
        ("Preview", {"fields": ("preview", "preview_player")}),
        ("Timestamps", {"fields": ("created_at",)}),
    )

    def preview_player(self, obj):
        if not obj.preview:
            return "—"
        return mark_safe(
            f'<audio controls style="max-width:260px;">'
            f'  <source src="{obj.preview.url}" type="audio/mpeg">'
            f'  Your browser does not support the audio element.'
            f'</audio>'
        )
    preview_player.short_description = "Preview"


# =========== AVATAR ===========
@admin.register(Avatar)
class AvatarAdmin(admin.ModelAdmin):
    actions = ["bulk_resave"]
    list_display = ("name", "gender", "category", "preview", "created_at")
    search_fields = ("name",)
    list_filter = ("gender", "category", "created_at")
    readonly_fields = ("created_at", "preview")
    fieldsets = (
        ("Identity", {"fields": ("name", "gender", "category")}),
        ("Files", {"fields": ("datafile", "frameworkfile", "wasmfile")}),
        ("Images", {"fields": ("thumbnail", "preview")}),
        ("Timestamps", {"fields": ("created_at",)}),
    )

    def preview(self, obj):
        img = obj.thumbnail
        if not img:
            return "—"
        return format_html('<img src="{}" style="max-height:70px;border-radius:8px;" />', img.url)
    preview.short_description = "Preview"

    def bulk_resave(self, request, queryset):
        for obj in queryset:
            obj.save()
        self.message_user(request, f"✅ Bulk-saved {queryset.count()} Avatar(s).", level=messages.SUCCESS)
    bulk_resave.short_description = "💾 Bulk Save Selected"


# =========== AGENT ===========
@admin.register(Agent)
class AgentAdmin(admin.ModelAdmin):
    form = AgentAdminForm

    actions = ["activate_selected", "deactivate_selected", "bulk_resave"]
    list_display = ("name", "user", "avatar", "voice", "is_active", "bot_id", "created_at", "preview")
    search_fields = ("name", "bot_id", "user__username")
    list_filter = ("is_active", "user", "created_at")
    readonly_fields = ("created_at", "updated_at", "preview")

    fieldsets = (
        ("Identity", {"fields": ("user", "name", "company", "bot_id", "is_active")}),
        ("Associations", {"fields": ("avatar", "voice", "thumbnail")}),
        ("Behavior", {"fields": ("welcome", "role", "persona", "prompt")}),
        ("Tools & Websites", {"fields": ("max_tokens", "tools", "websites")}),
        ("Timestamps", {"fields": ("created_at", "updated_at")}),
    )

    def preview(self, obj):
        img = getattr(obj, "thumbnail", None) or getattr(getattr(obj, "avatar", None), "thumbnail", None)
        url = getattr(img, "url", None)
        return format_html('<img src="{}" style="max-height:80px;border-radius:10px;" />', url) if url else "—"
    preview.short_description = "Preview"

    def activate_selected(self, request, queryset):
        updated = queryset.update(is_active=True)
        self.message_user(request, f"✅ Activated {updated} Agent(s).", level=messages.SUCCESS)
    activate_selected.short_description = "✔️ Activate"

    def deactivate_selected(self, request, queryset):
        updated = queryset.update(is_active=False)
        self.message_user(request, f"📴 Deactivated {updated} Agent(s).", level=messages.INFO)
    deactivate_selected.short_description = "📴 Deactivate"

    def bulk_resave(self, request, queryset):
        for obj in queryset:
            obj.save()
        self.message_user(request, f"💾 Re-saved {queryset.count()} Agent(s).", level=messages.SUCCESS)
    bulk_resave.short_description = "💾 Bulk Save Selected"