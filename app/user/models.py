import os
import uuid
import logging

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

# =======================================
# Custom User Manager
# =======================================

class UserManager(BaseUserManager):
    use_in_migrations = True

    def create_user(self, email, password=None, **extra_fields):
        if not email:
            raise ValueError("An email address is required.")
        email = self.normalize_email(email)
        extra_fields.setdefault('is_active', True)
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
