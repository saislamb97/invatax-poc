# Standard library
import logging
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Q
from typing import List, Optional
from django.shortcuts import redirect
from django.urls import reverse
from agent.constants import PERSONALITY_OPTIONS, MOODS, build_grouped_voices
from agent.models import Agent, Voice, AgentAppearance
from memory.forms import KnowledgeForm, _validate_uploaded_file
from memory.models import Knowledge
from django.conf import settings
from .forms import WelcomePromptForm
from mcp.forms import (
    WhatsAppEndpointForm, MessengerEndpointForm, InstagramEndpointForm, TelegramEndpointForm,
    EmailCredentialForm, CalendarCredentialForm, EmailCredential, CalendarCredential
)
from mcp.models import WhatsAppEndpoint, MessengerEndpoint, InstagramEndpoint, TelegramEndpoint
from agent.utils import (
    get_preset_thumbnails, 
    _parse_headerbg, 
    with_static_base, 
    _abs, 
    is_media_url, 
    absolutize_media
)

log = logging.getLogger(__name__)

BASE_URL = getattr(settings, "BASE_URL", getattr(settings, "BASE_URL", "http://127.0.0.1:8000")).rstrip("/")

# ================================
# Utilities / helpers
# ================================

def redirect_with_agent(agent: Agent, container: Optional[str] = None, action: Optional[str] = None):
    """Helper to redirect back to agent_profile with consistent query params."""
    url = reverse("agent:agent_profile") + f"?bot_id={agent.bot_id}"
    if container:
        url += f"&container={container}"
    if action:
        url += f"&action={action}"
    return redirect(url)


def _filtered_qs(user, search, status, order):
    """Build a filtered/sorted queryset for the current user using search (name/company), status, and order."""
    qs = Agent.objects.filter(user=user).select_related("appearance")
    if search:
        qs = qs.filter(Q(name__icontains=search) | Q(company__icontains=search))
    if status == 'Active':
        qs = qs.filter(is_active=True)
    elif status == 'Inactive':
        qs = qs.filter(is_active=False)
    qs = qs.order_by('-created_at' if order == 'newest' else 'created_at')
    return qs


def _ensure_appearance(agent: Agent) -> AgentAppearance:
    """Guarantee an AgentAppearance row exists for this agent."""
    appearance, _ = AgentAppearance.objects.get_or_create(agent=agent)
    return appearance


def build_agent_context(request, agent: Agent):
    """Centralized context builder for the edit view."""
    # Always ensure appearance exists for downstream usage
    appearance = _ensure_appearance(agent)

    grouped_voices = build_grouped_voices()
    memory_upload_form = KnowledgeForm()
    memories = Knowledge.objects.filter(user=request.user, agent=agent).order_by("-created_at")

    # Connections (instances for forms)
    wa_inst = (
        WhatsAppEndpoint.objects.filter(user=request.user, agent=agent)
        .order_by("-created_at").first()
        or WhatsAppEndpoint(user=request.user, agent=agent)
    )
    ms_inst = (
        MessengerEndpoint.objects.filter(user=request.user, agent=agent)
        .order_by("-created_at").first()
        or MessengerEndpoint(user=request.user, agent=agent)
    )
    ig_inst = (
        InstagramEndpoint.objects.filter(user=request.user, agent=agent)
        .order_by("-created_at").first()
        or InstagramEndpoint(user=request.user, agent=agent)
    )
    tg_inst = (
        TelegramEndpoint.objects.filter(user=request.user, agent=agent)
        .order_by("-created_at").first()
        or TelegramEndpoint(user=request.user, agent=agent)
    )

    whatsapp_form = WhatsAppEndpointForm(request.POST or None, instance=wa_inst)
    messenger_form = MessengerEndpointForm(request.POST or None, instance=ms_inst)
    instagram_form = InstagramEndpointForm(request.POST or None, instance=ig_inst)
    telegram_form = TelegramEndpointForm(request.POST or None, instance=tg_inst)

    # Credentials
    em_inst = (
        EmailCredential.objects.filter(user=request.user, agent=agent)
        .order_by("-created_at").first()
        or EmailCredential(user=request.user, agent=agent)
    )
    cal_inst = (
        CalendarCredential.objects.filter(user=request.user, agent=agent)
        .order_by("-created_at").first()
        or CalendarCredential(user=request.user, agent=agent)
    )

    email_form = EmailCredentialForm(request.POST or None, instance=em_inst)
    calendar_form = CalendarCredentialForm(request.POST or None, instance=cal_inst)

    # Appearance data for UI
    preset_thumbnails = get_preset_thumbnails(request)  # absolute STATIC URLs
    uploaded_thumbnails = []
    if appearance.thumbnail:
        uploaded_thumbnails = [{"image": {"url": _abs(appearance.thumbnail.url, request)}}]  # absolute MEDIA URL
    upload_slots_total = 1
    upload_slots_remaining = max(0, upload_slots_total - len(uploaded_thumbnails))
    selected_thumbnail = appearance.selected_thumbnail or (
        _abs(appearance.thumbnail.url, request) if appearance.thumbnail else ""
    )

    context = {
        "user": request.user,
        "agent": agent,
        "bot_id": str(agent.bot_id),
        "base_url": BASE_URL,
        "personality_options": PERSONALITY_OPTIONS,
        "welcomePromtFrom": WelcomePromptForm(instance=agent),
        "grouped_voices": grouped_voices,
        "moods": MOODS,
        "memory_upload_form": memory_upload_form,
        "memories": memories,

        # Channel forms + existing objects (if saved)
        "whatsapp_form": whatsapp_form,
        "messenger_form": messenger_form,
        "instagram_form": instagram_form,
        "telegram_form": telegram_form,
        "whatsapp": wa_inst if isinstance(wa_inst, WhatsAppEndpoint) and wa_inst.pk else None,
        "messenger": ms_inst if isinstance(ms_inst, MessengerEndpoint) and ms_inst.pk else None,
        "instagram": ig_inst if isinstance(ig_inst, InstagramEndpoint) and ig_inst.pk else None,
        "telegram": tg_inst if isinstance(tg_inst, TelegramEndpoint) and tg_inst.pk else None,

        # Credentials
        "email_form": email_form,
        "calendar_form": calendar_form,
        "email_cred": em_inst if isinstance(em_inst, EmailCredential) and em_inst.pk else None,
        "calendar_cred": cal_inst if isinstance(cal_inst, CalendarCredential) and cal_inst.pk else None,

        # Appearance
        "preset_thumbnails": preset_thumbnails,
        "uploaded_thumbnails": uploaded_thumbnails,
        "upload_slots_remaining": upload_slots_remaining,
        "selected_thumbnail": selected_thumbnail,
    }
    return context


# ================================
# Section Handlers
# ================================

def _handle_name_role_company(request, agent: Agent):
    updated = []
    field_map = {"name": "Name", "role": "Role", "company": "Company"}
    for fld, label in field_map.items():
        new_val = (request.POST.get(fld) or "").strip()
        if new_val and new_val != getattr(agent, fld, ""):
            setattr(agent, fld, new_val)
            updated.append(label)
    if updated:
        # keep minimal update set
        agent.save(update_fields=[f.lower() for f in field_map if field_map[f] in updated])
        messages.success(request, f"{', '.join(updated)} updated successfully.")
    else:
        messages.info(request, "No changes detected.")
    return redirect_with_agent(agent, container="identity-container")


def _handle_welcome_prompt(request, agent: Agent):
    form = WelcomePromptForm(request.POST, instance=agent)
    if form.is_valid():
        changed = form.changed_data
        form.save()
        if changed:
            # prettify names
            pretty = ["Welcome message" if c == "welcome" else "Prompt" if c == "prompt" else c for c in changed]
            messages.success(request, f"{' and '.join(pretty)} updated successfully.")
        else:
            messages.info(request, "No changes detected.")
    else:
        messages.error(request, "Please correct errors in the form.")
    return redirect_with_agent(agent, container="role-container")


def _handle_voice_personality(request, agent: Agent):
    changed = []
    mood_id = (request.POST.get("mood_id") or "").strip()
    mood_map = {m["id"]: m for m in MOODS}

    if mood_id in mood_map:
        new_desc = mood_map[mood_id]["desc"]
        if new_desc and new_desc != (agent.persona or ""):
            agent.persona = new_desc
            changed.append("Persona")
    else:
        messages.error(request, "Invalid mood selection.")
        return redirect_with_agent(agent, container="personality-container")

    voice_pk = request.POST.get("voiceId")
    if voice_pk:
        try:
            if not agent.voice or str(agent.voice.pk) != str(voice_pk):
                agent.voice = Voice.objects.get(pk=voice_pk)
                changed.append("Voice")
        except Voice.DoesNotExist:
            messages.error(request, "Selected voice does not exist.")
            return redirect_with_agent(agent, container="personality-container")

    if changed:
        agent.save()
        messages.success(request, f"{' and '.join(changed)} updated successfully.")
    else:
        messages.info(request, "No changes detected.")

    return redirect_with_agent(agent, container="personality-container")


def _handle_memory_upload(request, agent: Agent, user):
    files = request.FILES.getlist("file")
    if not files:
        messages.error(request, "No file submitted.")
        return redirect_with_agent(agent, container="memory-container")

    created, errors = 0, []
    for f in files:
        try:
            _validate_uploaded_file(f)
            Knowledge.objects.create(user=user, agent=agent, file=f)
            created += 1
        except ValidationError as e:
            errors.extend([f"{f.name}: {msg}" for msg in e.messages])

    if created:
        messages.success(request, f"{created} file(s) uploaded to memory.")
    for msg in errors:
        messages.error(request, msg)
    return redirect_with_agent(agent, container="memory-container")


def _handle_websites(request, agent: Agent):
    new_urls = [u.strip() for u in request.POST.getlist("new_urls") if u.strip()]
    if new_urls:
        agent.websites = new_urls
        agent.save(update_fields=["websites"])
        messages.success(request, "Websites saved successfully.")
    else:
        messages.error(request, "Please enter at least one valid website URL.")
    return redirect_with_agent(agent, container="messageContainer", action="website")


def _handle_endpoint(request, agent: Agent, form_cls, instance, channel: str, container="messageContainer"):
    form = form_cls(request.POST or None, instance=instance)
    if form.is_valid():
        form.save()
        messages.success(request, f"{channel} settings saved.")
    else:
        messages.error(request, f"Fix the {channel} errors and try again.")
    return redirect_with_agent(agent, container=container, action=channel.lower())


def _handle_email_credentials(request, agent: Agent, user, instance):
    form = EmailCredentialForm(request.POST, instance=instance)
    if form.is_valid():
        obj = form.save(commit=False)
        obj.user = user
        obj.agent = agent
        obj.save()
        messages.success(request, "Email credentials saved.")
    else:
        messages.error(request, "Fix the Email credential errors and try again.")
    return redirect_with_agent(agent, container="calendarContainer", action="email")


def _handle_calendar_credentials(request, agent: Agent, user, instance):
    form = CalendarCredentialForm(request.POST, instance=instance)
    if form.is_valid():
        obj = form.save(commit=False)
        obj.user = user
        obj.agent = agent
        obj.save()
        messages.success(request, f"Calendar credentials saved for {obj.get_provider_display()}.")
    else:
        messages.error(request, "Fix the Calendar credential errors and try again.")
    return redirect_with_agent(agent, container="calendarContainer", action="calendar")


def _handle_appearance(request, agent: Agent):
    appearance = _ensure_appearance(agent)
    changes = []
    
    # 1) header_bg (JSON or hex)
    raw_headerbg = (request.POST.get("header_bg") or "").strip()
    new_headerbg = _parse_headerbg(raw_headerbg)
    if new_headerbg != (appearance.header_bg or {}):
        appearance.header_bg = new_headerbg
        changes.append("Header background changed")

    # 2) color fields
    label_map = {
        "header_text": "Header text",
        "agent_bubble": "Agent bubble",
        "user_bubble": "User bubble",
        "agent_text": "Agent text",
        "user_text": "User text",
    }
    for fld, label in label_map.items():
        val = request.POST.get(fld)
        if val and val != getattr(appearance, fld):
            setattr(appearance, fld, val)
            changes.append(f"{label} {val}")

    # 3) toggles (bools)
    def as_bool(v: Optional[str]) -> bool:
        return str(v).lower() == "true"

    toggles_updated = dict(appearance.toggles or {})
    toggles_changed_bits = []
    for key, nice in [("attachment", "Attachment"), ("brandinglogo", "Branding logo"),
                      ("minimizeview", "Minimize view"), ("showemoji", "Emoji")]:
        new_val = as_bool(request.POST.get(key))
        old_val = bool(toggles_updated.get(key, False))
        if new_val != old_val:
            toggles_updated[key] = new_val
            toggles_changed_bits.append(f"{nice} {'on' if new_val else 'off'}")
    if toggles_changed_bits:
        appearance.toggles = toggles_updated
        changes.extend(toggles_changed_bits)

    # 4) selected_thumbnail (preset or media URL)
    sel = (request.POST.get("selected_thumbnail") or "").strip()
    if sel and not sel.startswith("data:") and len(sel) <= 255:
        # allow static or media refs; do not auto-select uploads here
        if is_media_url(sel):
            abs_media = absolutize_media(sel, request)
            if abs_media != appearance.selected_thumbnail:
                appearance.selected_thumbnail = abs_media
                changes.append("New thumbnail selected")
        else:
            abs_static = with_static_base(sel, request)
            if abs_static != appearance.selected_thumbnail:
                appearance.selected_thumbnail = abs_static
                changes.append("New thumbnail selected")

    # 5) uploaded thumbnail (store file ONLY)
    uploaded_files = [f for k, f in request.FILES.items() if k.startswith("thumbnail_")]
    if uploaded_files:
        appearance.thumbnail = uploaded_files[0]
        # (selection remains as-is, UX decides)
        changes.append("Thumbnail uploaded")

    appearance.save()

    # bust the agent cache after saving appearance
    if hasattr(agent, "cache_delete"):
        agent.cache_delete()

    if changes:
        messages.success(request, "Appearance updated. " + "; ".join(changes) + ".")
    else:
        messages.info(request, "No changes detected.")

    return redirect_with_agent(agent, container="appearance-panel")

