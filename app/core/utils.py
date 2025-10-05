import os
import uuid
from django.conf import settings
from django.utils.text import slugify


# ===========================
#         Path Utils
# ===========================
def _safe_slug(val: str | None, fallback: str) -> str:
    """
    Safely slugify a string. Falls back to provided default if slug is empty.
    """
    return slugify((val or "").strip()) or fallback


def project_asset_upload_path(instance, filename: str) -> str:
    """
    Build a safe upload path for project assets:
      project/<slugified-project-name>/<uuid>_<original-filename>
    """
    project_slug = _safe_slug(getattr(instance, "name", None), "project")
    unique_filename = f"{uuid.uuid4().hex}_{filename}"
    return os.path.join("project", project_slug, unique_filename)


def project_video_upload_path(instance, filename: str) -> str:
    """
    Build a safe upload path for project help videos.

    Example output:
      project/videos/<safe-project-slug>/<safe-section>/<uuid>_<original-filename>
    """
    project_slug = _safe_slug(getattr(instance.project, "name", None), "project")
    section_slug = _safe_slug(getattr(instance, "section", None), "general")
    unique_filename = f"{uuid.uuid4().hex}_{filename}"
    return os.path.join("project", "videos", project_slug, section_slug, unique_filename)

# ===========================
#         Defaults
# ===========================
def default_footer() -> dict:
    """
    Default footer information (can be overridden via Django settings).
    """
    return {
        "copyright": getattr(
            settings, "FOOTER_COPYRIGHT", "© 2025 TEAM AI — All rights reserved."
        ),
        "contact_email": getattr(settings, "FOOTER_CONTACT_EMAIL", "contact@teamai.com"),
    }
