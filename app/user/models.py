import os
import uuid
import secrets
import logging

from django.conf import settings
from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.db import models
from core.constants import COUNTRY_CHOICES

# =======================================
# Logger Setup
# =======================================
logger = logging.getLogger(__name__)

# =======================================
# Utility Functions
# =======================================

def profile_upload_path(instance, filename):
    """
    Generate path for uploaded profile image.
    """
    name_part = (instance.username or instance.email.split('@')[0]).lower().replace(" ", "_")
    return os.path.join(f'profiles/{name_part}/', f"{uuid.uuid4().hex}_{filename}")

def create_unique_username(email):
    """
    Generate a unique username based on the user's email prefix.
    """
    base = email.split('@')[0]
    username = base
    counter = 1
    while User.objects.filter(username=username).exists():
        username = f"{base}{counter}"
        counter += 1
    return username

# Default allowed websites
def default_allowed_origins():
    BASE_URL = getattr(settings, "BASE_URL", "http://localhost:8002")
    return [
        "http://127.0.0.1:8002",
        "http://localhost:8002",
        "http://127.0.0.1:3000",
        "http://localhost:3000",
        BASE_URL,
    ]

# =======================================
# Custom User Manager
# =======================================

class UserManager(BaseUserManager):
    use_in_migrations = True

    def create_user(self, email, password=None, **extra_fields):
        if not email:
            raise ValueError("An email address is required.")
        email = self.normalize_email(email)
        extra_fields.setdefault("is_active", True)
        user = self.model(email=email, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)

        if not extra_fields.get("is_staff") or not extra_fields.get("is_superuser"):
            raise ValueError("Superuser must have is_staff=True and is_superuser=True.")
        return self.create_user(email, password, **extra_fields)

# =======================================
# Custom User Model
# =======================================

class User(AbstractUser):
    email = models.EmailField(unique=True)
    username = models.CharField(max_length=150, unique=True, null=True, blank=True)
    profile = models.ImageField(upload_to=profile_upload_path, blank=True, null=True)

    country = models.CharField(
        max_length=2, choices=COUNTRY_CHOICES, default="MY", blank=True, null=True
    )
    company = models.CharField(max_length=255, blank=True)
    postcode = models.CharField(max_length=20, blank=True)
    address = models.CharField(max_length=255, blank=True)
    website = models.URLField(blank=True)

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []

    objects = UserManager()

    class Meta:
        indexes = [models.Index(fields=["email"])]
        verbose_name = "User"
        verbose_name_plural = "Users"

    def __str__(self):
        return self.email

    def save(self, *args, **kwargs):
        if not self.username:
            self.username = create_unique_username(self.email)
        super().save(*args, **kwargs)


# -----------------------------
# ApiAuth model
# -----------------------------
class ApiAuth(models.Model):
    """
    API key auth / allowlist for frontend and WS access.

    NOTE: For production hardening you almost certainly want to store a hash
    instead of the raw api_key. In that model you'd keep api_key_hash here,
    and only show the plaintext key once on creation.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="api_auths",
        db_index=True,
    )

    name = models.CharField(max_length=150, help_text="Human label for this key (per client/app).")
    description = models.TextField(blank=True, default="")
    api_key = models.CharField(max_length=100, unique=True, editable=False, db_index=True)

    allowed_origins = models.JSONField(default=default_allowed_origins, blank=True, help_text="Allowed Origin/Host/IP patterns for this key.")
    public_id = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)

    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True, db_index=True)

    class Meta:
        indexes = [
            models.Index(fields=["user", "created_at"]),
            models.Index(fields=["api_key"]),
        ]
        ordering = ["-created_at"]
        verbose_name = "API Auth"
        verbose_name_plural = "API Auths"
        unique_together = ("user", "name")

    def __str__(self) -> str:
        return f"ApiAuth<{self.name}>"

    def save(self, *args, **kwargs):
        """
        Auto-generate api_key if missing.
        Currently this stores plaintext. To upgrade later:
        - generate plaintext_key = secrets.token_urlsafe(32)
        - hash it before save (e.g. sha256) into api_key_hash
        - return plaintext once to caller.
        """
        if not self.api_key:
            self.api_key = secrets.token_urlsafe(32)
        super().save(*args, **kwargs)


# ---------------------------------------------------------------------
# ApiUser: third-party external users
# ---------------------------------------------------------------------
class ApiUser(models.Model):
    """
    Represents an external end-user coming via an API client (third-party).
    Each visitor/session can optionally be tied to an ApiUser for mapping.
    """

    api_auth = models.ForeignKey(
        ApiAuth, on_delete=models.CASCADE, related_name="api_users", db_index=True
    )
    external_user_id = models.CharField(
        max_length=255,
        help_text="The unique user ID provided by the third-party system.",
        db_index=True,
    )

    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("api_auth", "external_user_id")
        indexes = [models.Index(fields=["api_auth", "external_user_id"])]
        verbose_name = "API User"
        verbose_name_plural = "API Users"
        ordering = ["-created_at"]

    def __str__(self):
        return f"ApiUser<{self.api_auth.name}:{self.external_user_id}>"