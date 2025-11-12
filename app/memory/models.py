from __future__ import annotations
import hashlib
import logging
import os
import re
import uuid
from django.db import models
from django.db.models import UniqueConstraint
from tempfile import NamedTemporaryFile
from django.utils import timezone
from django.core.files.storage import default_storage
from django.core.validators import FileExtensionValidator
from typing import Any, Dict, List, Set, Tuple
from memory.utils import knowledge_upload_path
from user.models import User, ApiUser
from agent.models import Agent
from memory.doc_extract import SUPPORTED_EXTS, extract


logger = logging.getLogger(__name__)

# =============================================================================
# Utilities
# =============================================================================

# allow \t \n, strip other control chars
_CTRL_RE = re.compile(r"[\x00\x01-\x08\x0B\x0C\x0E-\x1F\x7F]")


def generate_thread_id() -> str:
    """Generate external-facing thread_id like 'user_<16hex>'."""
    return f"user_{uuid.uuid4().hex[:16]}"


def _slugify(s: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (s or "").strip().lower())
    return re.sub(r"-{2,}", "-", s).strip("-") or "agent"


def _ext_of(name: str) -> str:
    return os.path.splitext(name or "")[1].lower()


def _strip_ctrl(s: Any) -> str:
    """Remove control chars except \\t, \\n; normalize newlines."""
    s = str(s or "").replace("\r\n", "\n").replace("\r", "\n")
    return _CTRL_RE.sub("", s)


def _clean_json(obj: Any) -> Any:
    """Recursively remove control chars from dict/list values."""
    if isinstance(obj, dict):
        return {k: _clean_json(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_clean_json(v) for v in obj]
    if isinstance(obj, str):
        return _strip_ctrl(obj)
    return obj


# ---------------------------------------------------------------------
# Base models
# ---------------------------------------------------------------------
class TimeStampedModel(models.Model):
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class TenantModel(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="%(class)ss")
    agent = models.ForeignKey(Agent, on_delete=models.CASCADE, related_name="%(class)ss")

    class Meta:
        abstract = True

    @property
    def tenant(self) -> tuple[int, int | None]:
        return (self.user_id, self.agent_id)


# ---------------------------------------------------------------------
# Knowledge: uploaded file + extracted text
# ---------------------------------------------------------------------
class Knowledge(TenantModel, TimeStampedModel):
    file = models.FileField(upload_to=knowledge_upload_path, null=True, blank=True)
    mime_type = models.CharField(max_length=100, blank=True, default="")
    title = models.CharField(max_length=300, blank=True, default="")
    meta = models.JSONField(default=dict, blank=True)
    content = models.TextField(blank=True, default="")

    status = models.CharField(
        max_length=20,
        choices=[
            ("pending", "Pending"),
            ("processing", "Processing"),
            ("indexed", "Indexed"),
            ("failed", "Failed"),
        ],
        default="pending",
        db_index=True,
    )

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "agent", "created_at"]),
            models.Index(fields=["status", "created_at"]),
        ]
        verbose_name = "Knowledge"
        verbose_name_plural = "Knowledge"

    def __str__(self) -> str:
        return self.title or (self.file.name if self.file else f"Knowledge#{self.pk}")


# ---------------------------------------------------------------------
# Visitor
# ---------------------------------------------------------------------
def generate_thread_id() -> str:
    """Generate a prefixed 16-character thread ID like 'user_a12f9b3e87d41c9f'."""
    return f"user_{uuid.uuid4().hex[:16]}"


class Visitor(TenantModel, TimeStampedModel):
    """Represents a visitor interacting with an Agent."""

    thread_id = models.CharField(
        max_length=100, unique=True, db_index=True, default=generate_thread_id
    )
    ip_address = models.GenericIPAddressField(blank=True, null=True)
    origin = models.CharField(max_length=500, blank=True, default="")

    # 🔗 Optional link to an API user (if visitor originated from external API)
    api_user = models.ForeignKey(
        ApiUser, on_delete=models.SET_NULL, related_name="visitors", null=True, blank=True
    )

    class Meta:
        indexes = [models.Index(fields=["user", "agent", "created_at"])]
        ordering = ["-created_at"]
        verbose_name = "Visitor"
        verbose_name_plural = "Visitors"

    def __str__(self) -> str:
        return f"Visitor<{self.thread_id}>"


# ---------------------------------------------------------------------
# Chat history
# ---------------------------------------------------------------------
class Chat(TimeStampedModel):
    """Chat history between a visitor and an agent."""

    visitor = models.ForeignKey(
        Visitor, on_delete=models.CASCADE, related_name="chats", db_index=True
    )
    query = models.TextField()
    answer = models.TextField(blank=True, default="")
    citations = models.JSONField(default=list, blank=True)
    meta = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["visitor", "created_at"]),
            models.Index(fields=["created_at"]),
        ]
        verbose_name = "Chat"
        verbose_name_plural = "Chats"

    def __str__(self):
        return (
            f"Chat:visitor={self.visitor.thread_id}, "
            f"agent={self.visitor.agent.bot_id} @ {self.created_at:%Y-%m-%d %H:%M}"
        )


# =============================================================================
# Document
# =============================================================================

def document_upload_path(instance: "Document", filename: str) -> str:
    """
    Keep original basename but segregate by visitor thread_id.
    """
    thread_id = _slugify(getattr(instance.visitor, "thread_id", "thread"))
    base = os.path.basename(filename or "")
    return f"documents/{thread_id}/{base}"


class Document(TimeStampedModel):
    class IndexStatus(models.TextChoices):
        UNINDEXED = "unindexed", "Unindexed"
        INDEXED = "indexed", "Indexed"
        FAILED = "failed", "Failed"
        DUPLICATE = "duplicate", "Duplicate" 

    visitor = models.ForeignKey(Visitor, on_delete=models.CASCADE, related_name="documents")
    title = models.CharField(max_length=255, blank=True, default="")
    file = models.FileField(
        upload_to=document_upload_path,
        max_length=500,
        validators=[FileExtensionValidator(allowed_extensions=[e.lstrip(".") for e in sorted(SUPPORTED_EXTS)])],
    )
    content = models.TextField(blank=True, default="")
    meta = models.JSONField(blank=True, default=dict)
    index_status = models.CharField(max_length=16, choices=IndexStatus.choices, default=IndexStatus.UNINDEXED)
    search_terms = models.JSONField(blank=True, default=list)
    normalized_name = models.CharField(max_length=300, db_index=True, blank=True, default="")
    sha256 = models.CharField(max_length=64, db_index=True, blank=True, default="")

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["visitor", "created_at"]),
            models.Index(fields=["normalized_name"]),
            models.Index(fields=["sha256"]),
            models.Index(fields=["visitor", "normalized_name"]),
        ]
        constraints = [
            # Only enforce uniqueness when we actually have a hash value
            UniqueConstraint(
                fields=["visitor", "sha256"],
                name="unique_document_hash_per_visitor",
                condition=~models.Q(sha256=""),
            ),
        ]

    def __str__(self) -> str:
        return f"Document<{self.display_name} visitor={self.visitor_id}>"

    # -------------------------------------------------------------------------
    # Helpers
    # -------------------------------------------------------------------------
    @property
    def display_name(self) -> str:
        return self.title.strip() or os.path.basename(self.file.name or "")

    @staticmethod
    def _tokenize(s: str) -> List[str]:
        return [t for t in re.split(r"[^a-z0-9]+", (s or "").lower()) if t]

    @staticmethod
    def _variants(name: str) -> Set[str]:
        base = (name or "").strip()
        dotless = re.sub(r"\.[A-Za-z0-9]+$", "", base)
        return {base.lower(), _slugify(base), dotless.lower(), _slugify(dotless)}

    def refresh_search_terms(self) -> None:
        base_names = {self.title or "", os.path.basename(self.file.name or "")}
        variants: Set[str] = set().union(*(self._variants(n) | set(self._tokenize(n)) for n in base_names))
        # trim size to keep index small/deterministic
        self.normalized_name = _slugify(self.display_name)[:300]
        self.search_terms = sorted(filter(None, variants))[:100]

    def _reset_extraction_fields(self) -> None:
        self.index_status = self.IndexStatus.UNINDEXED
        self.content = ""
        self.meta = {}
        self.sha256 = ""

    # -------------------------------------------------------------------------
    # Extraction / Indexing
    # -------------------------------------------------------------------------
    def extract_and_index(self) -> None:
        """
        Extracts content and metadata from uploaded file.
        - Streams file to a temporary path (calculates sha256 on the fly)
        - Runs memory.extract.extract
        - Populates content/meta/title/hash/index_status
        """
        storage_path = self.file.name
        tmp_path = None

        try:
            # stream to temp file and hash
            with default_storage.open(storage_path, "rb") as src, NamedTemporaryFile(
                delete=False, suffix=_ext_of(storage_path) or ".bin"
            ) as tmp:
                hasher = hashlib.sha256()
                for chunk in iter(lambda: src.read(1024 * 1024), b""):
                    tmp.write(chunk)
                    hasher.update(chunk)
                tmp_path = tmp.name
                computed_sha = hasher.hexdigest()

            # run extractor
            result: Dict[str, Any] = extract(tmp_path, original_filename=os.path.basename(storage_path))
            result_sha = str(result.get("sha256") or computed_sha)

            # content/meta
            self.content = _strip_ctrl(result.get("content", ""))
            meta = {k: v for k, v in result.items() if k != "content"}
            self.meta = _clean_json(meta)

            # title if missing
            if not self.title.strip():
                self.title = _strip_ctrl(result.get("file_name") or os.path.basename(storage_path))

            self.sha256 = result_sha
            self.index_status = self.IndexStatus.INDEXED

        except Exception as e:
            logger.exception("document.extract_and_index failed: %s", e)
            # best-effort preview for diagnostics
            try:
                with default_storage.open(storage_path, "rb") as f:
                    preview = f.read(4000)
                self.content = _strip_ctrl(preview.decode("utf-8", errors="replace"))
            except Exception:
                self.content = ""
            self.meta = _clean_json({"error": str(e)})
            self.index_status = self.IndexStatus.FAILED

        finally:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    def save(self, *args, **kwargs) -> None:
        """
        Detect file changes and reset extraction fields if necessary.
        Always sanitize major text/JSON fields before save.
        """
        file_changed = not self.pk
        if self.pk:
            try:
                old_name = Document.objects.only("file").get(pk=self.pk).file.name
                file_changed = old_name != getattr(self.file, "name", old_name)
            except Document.DoesNotExist:
                file_changed = True

        if file_changed:
            self._reset_extraction_fields()

        self.refresh_search_terms()
        self.title = _strip_ctrl(self.title)
        self.content = _strip_ctrl(self.content)
        self.meta = _clean_json(self.meta)
        super().save(*args, **kwargs)
