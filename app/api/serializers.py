from __future__ import annotations
from typing import Any, Tuple
import json
import mimetypes
import re

from django.core.files.base import ContentFile
from django.db import transaction
from rest_framework import serializers

from agent.models import Voice, Avatar, Agent
from memory.models import Visitor, Chat, Knowledge, Document
from user.models import ApiUser

# ========= Utilities =========

class CoercingJSONField(serializers.JSONField):
    """
    Accepts dict/list/primitive OR a JSON-encoded string; returns proper Python obj.
    Ensures stored value is never a raw string when it should be JSON.
    """
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("allow_null", True)
        super().__init__(*args, **kwargs)

    def to_internal_value(self, data: Any):
        if isinstance(data, (dict, list)) or data is None:
            return super().to_internal_value(data)
        if isinstance(data, str):
            s = data.strip()
            if s == "":
                return None
            try:
                data = json.loads(s)
            except Exception:
                raise serializers.ValidationError("Invalid JSON: expected object/array or a valid JSON string.")
            return super().to_internal_value(data)
        return super().to_internal_value(data)


_DATA_URI_HEADER_RE = re.compile(r"^data:([^;,]+)?(?:;charset=[^;,]+)?;base64,", re.I)

def _parse_data_uri(s: str) -> Tuple[str, str]:
    s = (s or "").strip()
    if not s:
        return "application/octet-stream", ""
    if s.lower().startswith("data:") and "," in s:
        header, payload = s.split(",", 1)
        m = _DATA_URI_HEADER_RE.match(header + ",")
        mime = (m.group(1) if m and m.group(1) else "application/octet-stream")
        return mime, payload
    return "application/octet-stream", s

def _decode_b64_and_mime(s: str) -> Tuple[bytes, str]:
    import base64
    mime, payload = _parse_data_uri(s)
    if not payload:
        return b"", mime
    try:
        return base64.b64decode(payload, validate=True), mime
    except Exception:
        raise serializers.ValidationError("Invalid base64 payload (data URI supported).")

_MIME_EXT_OVERRIDES = {
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "application/pdf": ".pdf",
    "text/plain": ".txt",
    "application/json": ".json",
}
def _ext_from_mime(mime: str) -> str:
    if not mime:
        return ".bin"
    ext = _MIME_EXT_OVERRIDES.get(mime.lower()) or mimetypes.guess_extension(mime) or ".bin"
    return ext.lower()

def _safe_stem_from_title(title: str, fallback: str) -> str:
    base = (title or "").strip() or fallback
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", base).strip("-._")
    if not base:
        base = fallback
    return base[:80]

def _document_ext_allowed(ext: str) -> bool:
    """Check Document.file's FileExtensionValidator if present."""
    try:
        from django.core.validators import FileExtensionValidator
        f = Document._meta.get_field("file")
        for v in getattr(f, "validators", []):
            if isinstance(v, FileExtensionValidator):
                allowed = {e.lstrip(".").lower() for e in v.allowed_extensions}
                return ext.lstrip(".").lower() in allowed
    except Exception:
        return True
    return True

def _sniff_mime(blob: bytes, fallback: str) -> str:
    try:
        import magic  # optional
        m = magic.Magic(mime=True)
        sniffed = m.from_buffer(blob)
        return sniffed or fallback
    except Exception:
        return fallback

_MAX_UPLOAD_MB = 20
def _enforce_size(blob: bytes, label: str = "file"):
    if len(blob) > _MAX_UPLOAD_MB * 1024 * 1024:
        raise serializers.ValidationError(f"{label} too large; limit is {_MAX_UPLOAD_MB} MB.")


# ========= Voice (read/write) =========

class VoiceReadSerializer(serializers.ModelSerializer):
    class Meta:
        model = Voice
        fields = "__all__"

class VoiceWriteSerializer(serializers.ModelSerializer):
    preview_b64 = serializers.CharField(write_only=True, required=False, allow_blank=True)

    class Meta:
        model = Voice
        fields = ["name", "service", "voice_id", "gender", "preview_b64"]

    def create(self, validated):
        raw = validated.pop("preview_b64", "")
        voice = Voice.objects.create(**validated)
        if raw:
            blob, mime = _decode_b64_and_mime(raw)
            if not blob:
                raise serializers.ValidationError({"preview_b64": "Decoded to empty content."})
            _enforce_size(blob, "preview")
            ext = _ext_from_mime(_sniff_mime(blob, mime))
            voice.preview = ContentFile(blob, name=f"preview{ext}")
            voice.save(update_fields=["preview"])
        return voice

    def update(self, instance: Voice, validated):
        raw = validated.pop("preview_b64", "")
        for f, v in validated.items():
            setattr(instance, f, v)
        if raw:
            blob, mime = _decode_b64_and_mime(raw)
            if not blob:
                raise serializers.ValidationError({"preview_b64": "Decoded to empty content."})
            _enforce_size(blob, "preview")
            ext = _ext_from_mime(_sniff_mime(blob, mime))
            instance.preview = ContentFile(blob, name=f"preview{ext}")
        instance.save()
        return instance


# ========= Avatar (read/write) =========

class AvatarReadSerializer(serializers.ModelSerializer):
    class Meta:
        model = Avatar
        fields = ["id", "name", "gender", "category", "datafile", "frameworkfile", "wasmfile", "thumbnail", "created_at"]
        read_only_fields = fields

class AvatarWriteSerializer(serializers.ModelSerializer):
    datafile_b64 = serializers.CharField(write_only=True, required=False, allow_blank=True)
    frameworkfile_b64 = serializers.CharField(write_only=True, required=False, allow_blank=True)
    wasmfile_b64 = serializers.CharField(write_only=True, required=False, allow_blank=True)
    thumbnail_b64 = serializers.CharField(write_only=True, required=False, allow_blank=True)

    class Meta:
        model = Avatar
        fields = ["name", "gender", "category", "datafile_b64", "frameworkfile_b64", "wasmfile_b64", "thumbnail_b64"]

    def _assign_file(self, instance: Avatar, field: str, raw: str, fname: str):
        if not raw:
            return
        blob, mime = _decode_b64_and_mime(raw)
        if not blob:
            raise serializers.ValidationError({f"{field}_b64": "Decoded to empty content."})
        _enforce_size(blob, field)
        ext = _ext_from_mime(_sniff_mime(blob, mime))
        setattr(instance, field, ContentFile(blob, name=f"{fname}{ext}"))

    def create(self, validated):
        raw_files = {
            "datafile_b64": validated.pop("datafile_b64", ""),
            "frameworkfile_b64": validated.pop("frameworkfile_b64", ""),
            "wasmfile_b64": validated.pop("wasmfile_b64", ""),
            "thumbnail_b64": validated.pop("thumbnail_b64", ""),
        }
        avatar = Avatar.objects.create(**validated)
        self._assign_file(avatar, "datafile", raw_files["datafile_b64"], "data")
        self._assign_file(avatar, "frameworkfile", raw_files["frameworkfile_b64"], "framework")
        self._assign_file(avatar, "wasmfile", raw_files["wasmfile_b64"], "runtime")
        self._assign_file(avatar, "thumbnail", raw_files["thumbnail_b64"], "thumbnail")
        avatar.save()
        return avatar

    def update(self, instance: Avatar, validated):
        raw_files = {
            "datafile_b64": validated.pop("datafile_b64", ""),
            "frameworkfile_b64": validated.pop("frameworkfile_b64", ""),
            "wasmfile_b64": validated.pop("wasmfile_b64", ""),
            "thumbnail_b64": validated.pop("thumbnail_b64", ""),
        }
        for f, v in validated.items():
            setattr(instance, f, v)
        self._assign_file(instance, "datafile", raw_files["datafile_b64"], "data")
        self._assign_file(instance, "frameworkfile", raw_files["frameworkfile_b64"], "framework")
        self._assign_file(instance, "wasmfile", raw_files["wasmfile_b64"], "runtime")
        self._assign_file(instance, "thumbnail", raw_files["thumbnail_b64"], "thumbnail")
        instance.save()
        return instance


# ========= Agent (read/write) =========

class AgentReadSerializer(serializers.ModelSerializer):
    email = serializers.EmailField(source="user.email", read_only=True)
    voice = VoiceReadSerializer(read_only=True)
    avatar = AvatarReadSerializer(read_only=True)

    class Meta:
        model = Agent
        fields = [
            "bot_id", "email", "name", "company", "welcome", "persona", "role", "prompt",
            "max_tokens", "thumbnail", "voice", "avatar", "websites",
            "is_active", "created_at", "updated_at",
        ]
        read_only_fields = fields

class AgentWriteSerializer(serializers.ModelSerializer):
    thumbnail_b64 = serializers.CharField(write_only=True, required=False, allow_blank=True)

    class Meta:
        model = Agent
        fields = [
            "voice", "avatar",
            "name", "company", "welcome", "persona", "role", "prompt",
            "max_tokens", "thumbnail_b64",
            "websites", "is_active",
        ]
        extra_kwargs = {
            "company": {"required": False, "allow_blank": True},
            "welcome": {"required": False, "allow_blank": True},
            "persona": {"required": False, "allow_blank": True},
            "role": {"required": False, "allow_blank": True},
            "prompt": {"required": False, "allow_blank": True},
            "max_tokens": {"required": False},
            "websites": {"required": False},
            "is_active": {"required": False},
            "voice": {"required": False},
            "avatar": {"required": False},
        }

    def create(self, validated):
        b64 = validated.pop("thumbnail_b64", "")
        agent = Agent.objects.create(**validated)
        if b64:
            blob, mime = _decode_b64_and_mime(b64)
            if blob:
                _enforce_size(blob, "thumbnail")
                ext = _ext_from_mime(_sniff_mime(blob, mime))
                agent.thumbnail = ContentFile(blob, name=f"thumb{ext}")
                agent.save(update_fields=["thumbnail"])
        return agent

    def update(self, instance: Agent, validated):
        b64 = validated.pop("thumbnail_b64", "")
        for f, v in validated.items():
            setattr(instance, f, v)
        if b64:
            blob, mime = _decode_b64_and_mime(b64)
            if blob:
                _enforce_size(blob, "thumbnail")
                ext = _ext_from_mime(_sniff_mime(blob, mime))
                instance.thumbnail = ContentFile(blob, name=f"thumb{ext}")
        instance.save()
        return instance


# ========= ApiUser (read/write) =========

class ApiUserReadSerializer(serializers.ModelSerializer):
    class Meta:
        model = ApiUser
        fields = ["id", "external_user_id", "is_active", "created_at", "updated_at"]
        read_only_fields = ["id", "created_at", "updated_at"]

class ApiUserWriteSerializer(serializers.ModelSerializer):
    class Meta:
        model = ApiUser
        fields = ["external_user_id", "is_active"]
        extra_kwargs = {
            "external_user_id": {"required": True},
            "is_active": {"required": False},
        }


# ========= Visitor (read/write) =========

class VisitorReadSerializer(serializers.ModelSerializer):
    bot_id = serializers.UUIDField(source="agent.bot_id", read_only=True)

    class Meta:
        model = Visitor
        fields = ["thread_id", "bot_id", "ip_address", "origin", "created_at"]
        read_only_fields = fields

class VisitorWriteSerializer(serializers.ModelSerializer):
    """
    Creation flows through API key:
    - Accepts bot_id (required)
    - Optionally, external_user_id to link/create ApiUser under the same api_auth
    ip_address/origin are derived from request; ignored if provided.
    """
    bot_id = serializers.UUIDField(write_only=True, required=True)
    external_user_id = serializers.CharField(write_only=True, required=False, allow_blank=True)

    class Meta:
        model = Visitor
        fields = ["bot_id", "external_user_id"]


# ========= Chat (read/write) =========

class ChatReadSerializer(serializers.ModelSerializer):
    thread_id = serializers.CharField(source="visitor.thread_id", read_only=True)
    bot_id = serializers.UUIDField(source="visitor.agent.bot_id", read_only=True)

    class Meta:
        model = Chat
        fields = ["id", "thread_id", "bot_id", "query", "answer", "citations", "meta", "created_at", "updated_at"]
        read_only_fields = fields

class ChatWriteSerializer(serializers.ModelSerializer):
    thread_id = serializers.CharField(write_only=True, required=True)
    citations = CoercingJSONField(required=False)
    meta = CoercingJSONField(required=False)

    class Meta:
        model = Chat
        fields = ["thread_id", "query", "answer", "citations", "meta"]
        extra_kwargs = {"answer": {"required": False}}

    def create(self, validated):
        thread_id = validated.pop("thread_id")
        try:
            visitor = Visitor.objects.get(thread_id=thread_id)
        except Visitor.DoesNotExist:
            raise serializers.ValidationError({"thread_id": "Unknown thread_id."})
        return Chat.objects.create(visitor=visitor, **validated)

    def update(self, instance: Chat, validated):
        thread_id = validated.pop("thread_id", None)
        if thread_id:
            try:
                instance.visitor = Visitor.objects.get(thread_id=thread_id)
            except Visitor.DoesNotExist:
                raise serializers.ValidationError({"thread_id": "Unknown thread_id."})
        for f in ("query", "answer", "citations", "meta"):
            if f in validated:
                setattr(instance, f, validated[f])
        instance.save()
        return instance


# ========= Knowledge (read/write) =========

class KnowledgeReadSerializer(serializers.ModelSerializer):
    bot_id = serializers.UUIDField(source="agent.bot_id", read_only=True)

    class Meta:
        model = Knowledge
        fields = [
            "id", "bot_id", "title", "mime_type", "meta", "status",
            "file", "created_at", "updated_at",
        ]
        read_only_fields = fields

class KnowledgeWriteSerializer(serializers.ModelSerializer):
    bot_id = serializers.UUIDField(write_only=True, required=True)
    file_b64 = serializers.CharField(write_only=True, required=False, allow_blank=True)

    class Meta:
        model = Knowledge
        fields = ["bot_id", "title", "file_b64"]
        extra_kwargs = {
            "title": {"required": False, "allow_blank": True},
        }

    def create(self, validated):
        from agent.models import Agent  # avoid cycles
        bot_id = validated.pop("bot_id")
        file_b64 = validated.pop("file_b64", "")
        try:
            agent = Agent.objects.get(bot_id=bot_id)
        except Agent.DoesNotExist:
            raise serializers.ValidationError({"bot_id": "Unknown bot_id."})
        obj = Knowledge.objects.create(agent=agent, user=agent.user, **validated)
        if file_b64:
            blob, mime = _decode_b64_and_mime(file_b64)
            if blob:
                _enforce_size(blob, "file")
                ext = _ext_from_mime(_sniff_mime(blob, mime))
                stem = _safe_stem_from_title(obj.title, "knowledge")
                obj.file = ContentFile(blob, name=f"{stem}{ext}")
                obj.mime_type = mime or obj.mime_type
                obj.save(update_fields=["file", "mime_type"])
        return obj

    def update(self, instance: Knowledge, validated):
        file_b64 = validated.pop("file_b64", "")
        for f, v in validated.items():
            setattr(instance, f, v)
        if file_b64:
            blob, mime = _decode_b64_and_mime(file_b64)
            if blob:
                _enforce_size(blob, "file")
                ext = _ext_from_mime(_sniff_mime(blob, mime))
                stem = _safe_stem_from_title(instance.title or "knowledge", "knowledge")
                instance.file = ContentFile(blob, name=f"{stem}{ext}")
                if mime:
                    instance.mime_type = mime
        instance.save()
        return instance


# ========= Document (read/write) =========

class DocumentReadSerializer(serializers.ModelSerializer):
    thread_id = serializers.CharField(source="visitor.thread_id", read_only=True)
    bot_id = serializers.UUIDField(source="visitor.agent.bot_id", read_only=True)

    class Meta:
        model = Document
        fields = [
            "id", "thread_id", "bot_id",
            "title", "file", "meta", "index_status",
            "search_terms", "normalized_name", "sha256",
            "created_at", "updated_at",
        ]
        read_only_fields = fields

class DocumentWriteSerializer(serializers.ModelSerializer):
    thread_id = serializers.CharField(write_only=True, required=True)
    file_b64 = serializers.CharField(write_only=True, required=True)
    title = serializers.CharField(required=False, allow_blank=True, max_length=255)

    class Meta:
        model = Document
        fields = ["thread_id", "title", "file_b64"]

    @transaction.atomic
    def create(self, validated):
        thread_id = validated.pop("thread_id")
        file_b64 = validated.pop("file_b64")
        title = validated.pop("title", "")

        try:
            visitor = Visitor.objects.select_for_update().get(thread_id=thread_id)
        except Visitor.DoesNotExist:
            raise serializers.ValidationError({"thread_id": "Unknown thread_id."})

        blob, mime = _decode_b64_and_mime(file_b64)
        if not blob:
            raise serializers.ValidationError({"file_b64": "Decoded to empty content."})
        _enforce_size(blob, "file")

        mime = _sniff_mime(blob, mime)
        ext = _ext_from_mime(mime)
        if not _document_ext_allowed(ext):
            raise serializers.ValidationError(f"Unsupported or mismatched file type: {mime} ({ext}).")

        stem = _safe_stem_from_title(title, "document")
        filename = f"{stem}{ext}"

        obj = Document.objects.create(visitor=visitor, title=title or "")
        obj.file = ContentFile(blob, name=filename)
        obj.save(update_fields=["file"])
        return obj

    @transaction.atomic
    def update(self, instance: Document, validated):
        thread_id = validated.pop("thread_id", None)
        if thread_id:
            try:
                instance.visitor = Visitor.objects.get(thread_id=thread_id)
            except Visitor.DoesNotExist:
                raise serializers.ValidationError({"thread_id": "Unknown thread_id."})

        title = validated.pop("title", None)
        file_b64 = validated.pop("file_b64", None)

        if title is not None:
            instance.title = title or ""

        if file_b64:
            blob, mime = _decode_b64_and_mime(file_b64)
            if not blob:
                raise serializers.ValidationError({"file_b64": "Decoded to empty content."})
            _enforce_size(blob, "file")

            mime = _sniff_mime(blob, mime)
            ext = _ext_from_mime(mime)
            if not _document_ext_allowed(ext):
                raise serializers.ValidationError(f"Unsupported or mismatched file type: {mime} ({ext}).")
            stem = _safe_stem_from_title(instance.title or "document", "document")
            filename = f"{stem}{ext}"
            instance.file = ContentFile(blob, name=filename)

        instance.save()
        return instance
