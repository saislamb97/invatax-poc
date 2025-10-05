from __future__ import annotations

import base64
import hashlib
from django.conf import settings
from django.db import models
from cryptography.fernet import Fernet

# ---- Messaging channels (kept for convenience elsewhere if needed) ----
CHANNEL_CHOICES = (
    ("whatsapp", "WhatsApp"),
    ("messenger", "Messenger"),
    ("instagram", "Instagram"),
    ("telegram", "Telegram"),
)

# ---- Calendar providers ----
CAL_PROVIDER_CHOICES = (
    ("google", "Google Calendar"),
    ("microsoft", "Microsoft Outlook/Office 365"),
    ("apple_ics", "Apple Calendar via ICS Email"),
)

# ---- Email providers (send mail as the user) ----
EMAIL_PROVIDER_CHOICES = (
    ("gmail_api", "Gmail API"),
    ("microsoft_graph", "Microsoft Graph"),
    ("smtp", "SMTP"),
)

# Defaults (Meta)
DEFAULT_META_API_VERSION = "v21.0"

# ---- Tiny encrypted field (Fernet; key from SECRET_KEY) ----
_key = base64.urlsafe_b64encode(hashlib.sha256(settings.SECRET_KEY.encode("utf-8")).digest())
_FERNET = Fernet(_key)

class EncryptedTextField(models.TextField):
    """Transparent encryption/decryption using Fernet. Stores 'enc:<token>' in DB; returns plaintext in Python."""
    _prefix = "enc:"

    def deconstruct(self):
        name, path, args, kwargs = super().deconstruct()
        return name, path, args, kwargs  # migrations behave like TextField

    def from_db_value(self, value, expression, connection):
        if value is None or not isinstance(value, str):
            return value
        return self._dec(value)

    def to_python(self, value):
        if value is None or not isinstance(value, str):
            return value
        return self._dec(value)

    def get_prep_value(self, value):
        if value is None:
            return None
        if isinstance(value, str) and value.startswith(self._prefix):
            return value
        token = _FERNET.encrypt(str(value).encode("utf-8")).decode("ascii")
        return f"{self._prefix}{token}"

    def _dec(self, value: str) -> str:
        if not value.startswith(self._prefix):
            return value  # legacy/plaintext
        try:
            return _FERNET.decrypt(value[len(self._prefix):].encode("ascii")).decode("utf-8")
        except Exception:
            return value  # leave raw if decrypt fails
