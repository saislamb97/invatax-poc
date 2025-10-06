# security/ctx_processors.py
#
# Context processors inject **global variables** into every template.
# This avoids repeating queries or passing the same data manually
# from each view → you just reference them in templates directly.

import time

from core.models import ProjectConfig


def static_version(request):
    return {
        "STATIC_VERSION": int(time.time())
    }


def project_settings(request):
    """
    Provides the active ProjectConfig (singleton).
    Usage in templates:
        {{ project.name }}
        {{ project.logo.url }}
    Why:
        - Makes global branding (name, logo, banner, favicon, etc.)
          available in all templates automatically.
        - Pulled from cached ProjectConfig to avoid extra DB hits.
    """
    return {
        "project": ProjectConfig.get_cached()
    }