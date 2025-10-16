# settings.py — organized, environment-driven, and production-hardened
from __future__ import annotations

import logging
import os
from pathlib import Path
from datetime import datetime
from typing import Any, Dict, List, Tuple
from celery.schedules import crontab
from kombu import Queue
from corsheaders.defaults import default_headers
from dotenv import load_dotenv

# =============================================================================
# Base paths & env helpers
# =============================================================================
BASE_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = Path(os.getenv("PROJECT_ROOT", BASE_DIR.parent))

# Load .env from project root (if present)
load_dotenv(dotenv_path=PROJECT_ROOT / ".env")

def env_bool(key: str, default: bool = False) -> bool:
    return os.getenv(key, str(default)).strip().lower() in {"1", "true", "yes", "on"}


def env_int(key: str, default: int) -> int:
    raw = os.getenv(key)
    try:
        return int(raw) if raw is not None else default
    except (TypeError, ValueError):
        return default


def env_list(key: str, default: str = "", sep: str = ",") -> List[str]:
    return [item.strip() for item in os.getenv(key, default).split(sep) if item and item.strip()]


# =============================================================================
# Runtime flags & site basics
# =============================================================================
DEBUG = env_bool("DEBUG", False)
SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "insecure-dev-key")
BASE_URL = os.getenv("BASE_URL", "http://127.0.0.1:8002").rstrip("/")
SITE_ID = env_int("SITE_ID", 1)

# Storage toggle must be defined early (used later by static/media)
USE_S3 = env_bool("USE_S3", False)

# Hosts / proxies
ALLOWED_HOSTS = env_list("ALLOWED_HOSTS", "*")
USE_X_FORWARDED_HOST = True  # honor reverse proxy headers
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

# Global cache TTL used across app
CACHE_TTL = env_int("CACHE_TTL", 600)

# =============================================================================
# Installed apps
# =============================================================================
INSTALLED_APPS = [
    # ASGI / server
    "daphne",
    # Django admin Theme
    'simpleui',

    # Django core
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "django.contrib.sites",

    # Search / ES
    "django_elasticsearch_dsl",

    # Celery & CORS
    "corsheaders",
    "django_celery_beat",
    "django_celery_results",

    # API
    "rest_framework",
    "drf_spectacular",

    # UI helpers
    "widget_tweaks",
    "markdown_deux",
    "crispy_forms",
    "crispy_tailwind",
    "heroicons",

    # Storage & filters
    "storages",
    "django_filters",

    # Project apps
    "user",
    "core",
    "engine",
    "agent",
    "memory",
    "api",
    "security",
]

# =============================================================================
# Middleware (Base)
# =============================================================================
MIDDLEWARE = [
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",

    # Custom security middlewares
    "security.middleware.security.SecurityMiddleware",
    "security.middleware.media_handler.SmartMediaMiddleware",
    # "security.middleware.auto_logout.AutoLogoutMiddleware",
    # "security.middleware.block_mobile.BlockMobileDevicesMiddleware",
]

ROOT_URLCONF = "invatex.urls"
ASGI_APPLICATION = "invatex.asgi.application"

APPEND_SLASH = True
# X_FRAME_OPTIONS = "DENY"

# =============================================================================
# Templates
# =============================================================================
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
            "builtins": [
                "heroicons.templatetags.heroicons",
            ],
        },
    },
]

# =============================================================================
# CORS / CSRF
# =============================================================================
CORS_ALLOW_ALL_ORIGINS = env_bool("CORS_ALLOW_ALL_ORIGINS", True)
CORS_ALLOW_CREDENTIALS = True
CORS_ALLOW_HEADERS = list(default_headers)

CSRF_TRUSTED_ORIGINS: List[str] = [
    "https://*.tm8.ai",
    "http://127.0.0.1:8002",
    "http://127.0.0.1:3000",
]
if BASE_URL.startswith(("http://", "https://")):
    CSRF_TRUSTED_ORIGINS.append(BASE_URL)

# =============================================================================
# Auth / Accounts (Allauth + SAML)
# =============================================================================
AUTH_USER_MODEL = "user.User"

AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",            # admin + username/password
]

# =============================================================================
# Database (MySQL)
# =============================================================================
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.mysql",
        "NAME": os.getenv("DATABASE_NAME", "invatex"),
        "USER": os.getenv("DATABASE_USER", "root"),
        "PASSWORD": os.getenv("DATABASE_PASSWORD", "root"),
        "HOST": os.getenv("DATABASE_HOST", "localhost"),
        "PORT": os.getenv("DATABASE_PORT", "3306"),
        "OPTIONS": {"connect_timeout": 10},
    }
}

# =============================================================================
# Redis endpoints (split per subsystem; override via env)
# =============================================================================
REDIS_URL_CACHE    = os.getenv("REDIS_URL_CACHE",    "redis://localhost:6379/1")
REDIS_URL_CHANNELS = os.getenv("REDIS_URL_CHANNELS", "redis://localhost:6379/2")
REDIS_URL_CELERY   = os.getenv("CELERY_BROKER_URL",  "redis://localhost:6379/3")  # broker
REDIS_URL_RESULTS  = os.getenv("CELERY_RESULT_BACKEND", "redis://localhost:6379/4")

# =============================================================================
# Cache (Django)
# =============================================================================
CACHES: Dict[str, Any] = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": REDIS_URL_CACHE,
        # Optional: small key prefix if you share Redis across projects
        "KEY_PREFIX": os.getenv("CACHE_KEY_PREFIX", "invatex"),
    }
}

# =============================================================================
# Channels (Django Channels)
# =============================================================================
CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels_redis.core.RedisChannelLayer",
        "CONFIG": {"hosts": [REDIS_URL_CHANNELS]},
    }
}

# =============================================================================
# Celery (Redis broker/result)
# =============================================================================
# Core URLs
CELERY_BROKER_URL = REDIS_URL_CELERY
CELERY_RESULT_BACKEND = REDIS_URL_RESULTS

# Robust startup & connections
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
CELERY_BROKER_HEARTBEAT = int(os.getenv("CELERY_BROKER_HEARTBEAT", "30"))
CELERY_BROKER_POOL_LIMIT = int(os.getenv("CELERY_BROKER_POOL_LIMIT", "10"))

# Redis transport options
CELERY_BROKER_TRANSPORT_OPTIONS = {
    # If a worker dies mid-task, message becomes visible again after this many seconds
    "visibility_timeout": int(os.getenv("CELERY_REDIS_VISIBILITY_TIMEOUT", "3600")),
    "fanout_prefix": True,
    "fanout_patterns": True,
}

# Serialization & content
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"

CELERY_TASK_DEFAULT_QUEUE = "default"
CELERY_TASK_QUEUES = (
    Queue("default"),
    Queue("memory"),
)

# Timezone / tracking
CELERY_TIMEZONE = os.getenv("CELERY_TIMEZONE", os.getenv("TIME_ZONE", "Asia/Kuala_Lumpur"))
CELERY_TASK_TRACK_STARTED = True

# Delivery semantics / flow control
CELERY_TASK_ACKS_LATE = os.getenv("CELERY_TASK_ACKS_LATE", "true").lower() in {"1","true","yes","on"}
CELERY_WORKER_PREFETCH_MULTIPLIER = int(os.getenv("CELERY_WORKER_PREFETCH_MULTIPLIER", "1"))

# Results hygiene (disable if you don't need results)
CELERY_TASK_IGNORE_RESULT = os.getenv("CELERY_TASK_IGNORE_RESULT", "false").lower() in {"1","true","yes","on"}
CELERY_RESULT_EXPIRES = int(os.getenv("CELERY_RESULT_EXPIRES", "3600"))

# Optional hard limits (keep modest defaults; tune per workload)
CELERY_TASK_TIME_LIMIT = int(os.getenv("CELERY_TASK_TIME_LIMIT", "900"))       # hard limit (s)
CELERY_TASK_SOFT_TIME_LIMIT = int(os.getenv("CELERY_TASK_SOFT_TIME_LIMIT", "840"))  # soft limit (s)

# =============================================================================
# Celery Beat schedule
# =============================================================================

CELERY_BEAT_SCHEDULE = {
    "memory.prune_idle_visitors.every_30_min": {
        "task": "memory.tasks.prune_idle_visitors",
        "schedule": crontab(minute="*/30"),
        "options": {"queue": "memory"},
        "kwargs": {"minutes": 30},
    },
}

# =============================================================================
# DRF / Swagger
# =============================================================================
REST_FRAMEWORK = {
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_AUTHENTICATION_CLASSES": ["rest_framework.authentication.SessionAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 10,

    # 👇 add this line
    "EXCEPTION_HANDLER": "api.exceptions.custom_exception_handler",
}

# settings.py
SPECTACULAR_SETTINGS = {
    "TITLE": "invatex API",
    "DESCRIPTION": "Welcome to invatex Agent Portal.",
    "VERSION": "1.0.0",
    "SCHEMA_PATH_PREFIX": r"/api/",
    "COMPONENT_SPLIT_REQUEST": True,
    "COMPONENT_SPLIT_PATCH": True,

    # Use our Api-Key scheme globally
    "SECURITY": [{"apiKeyAuth": []}],

    "SECURITY_SCHEMES": {
        # Header-based API key: Authorization: Api-Key <key>
        "apiKeyAuth": {
            "type": "apiKey",
            "in": "header",
            "name": "Authorization",
            "description": "Enter exactly: `Api-Key YOUR_KEY_HERE`",
        },
        # keep bearer if you also use JWT elsewhere (optional)
        # "bearerAuth": {"type": "http", "scheme": "bearer", "bearerFormat": "JWT"},
    },

    "SWAGGER_UI_SETTINGS": {
        "deepLinking": True,
        "defaultModelsExpandDepth": -1,
        "persistAuthorization": True,  # <— Remember the key between page reloads
    },
    "REDOC_SETTINGS": {"lazyRendering": True, "expandSingleSchemaPage": False},
    "CONTACT": {
        "name": "invatex AI Agent Team",
        "email": "support@invatex.tm8.ai",
        "url": "https://invatex.tm8.ai",
    },
}

# =============================================================================
# Email
# =============================================================================
EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
EMAIL_HOST = os.getenv("EMAIL_HOST", "smtp.gmail.com")
EMAIL_PORT = env_int("EMAIL_PORT", 465)
EMAIL_USE_SSL = env_bool("EMAIL_USE_SSL", EMAIL_PORT == 465)
EMAIL_USE_TLS = env_bool("EMAIL_USE_TLS", EMAIL_PORT == 587 and not EMAIL_USE_SSL)
EMAIL_HOST_USER = os.getenv("EMAIL_HOST_USER")
EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD")
DEFAULT_FROM_EMAIL = os.getenv("EMAIL_FROM", EMAIL_HOST_USER or "noreply@localhost")

# =============================================================================
# Passwords
# =============================================================================
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 12}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
    {"NAME": "security.validators.ComplexPasswordValidator"},
]

# =============================================================================
# i18n / tz
# =============================================================================
LANGUAGE_CODE = "en-us"
TIME_ZONE = os.getenv("TIME_ZONE", "Asia/Kuala_Lumpur")
USE_I18N = True
USE_TZ = True

# =============================================================================
# Static / Media
# =============================================================================
# Always fine to keep extra static asset dirs
STATICFILES_DIRS = [BASE_DIR / "assets"]  # optional
BUILDER_JS_URL = os.getenv("BUILDER_JS_URL", "/static/js/build.loader.js")

if USE_S3:
    # ---- S3 + CloudFront basics ----
    AWS_STORAGE_BUCKET_NAME = os.getenv("AWS_STORAGE_BUCKET_NAME", "invatex")
    AWS_S3_REGION_NAME = os.getenv("AWS_S3_REGION_NAME", "ap-southeast-1")
    S3_CUSTOM_DOMAIN = os.getenv("AWS_S3_CUSTOM_DOMAIN", "invatex.tm8.ai")

    # Django URLS (must end with "/")
    STATIC_URL = f"https://{S3_CUSTOM_DOMAIN}/static/"
    MEDIA_URL  = f"https://{S3_CUSTOM_DOMAIN}/media/"

    # ---- Django 4.2+ STORAGES ----
    STORAGES = {
        # Default storage = MEDIA uploads
        "default": {
            "BACKEND": "storages.backends.s3.S3Storage",
            "OPTIONS": {
                "bucket_name": AWS_STORAGE_BUCKET_NAME,
                "region_name": AWS_S3_REGION_NAME,
                "signature_version": "s3v4",
                "addressing_style": "virtual",
                "location": "media",
                "custom_domain": S3_CUSTOM_DOMAIN,

                # Public media (clean URLs)
                "default_acl": None,       # rely on bucket policy / OAC
                "querystring_auth": False, # no ?X-Amz-...

                # Reasonable cache (tweak as needed)
                "object_parameters": {"CacheControl": "max-age=31536000, public"},

                # Avoid clobbering same-name uploads
                "file_overwrite": False,
            },
        },

        # Static files (collectstatic) with hashed names
        "staticfiles": {
            "BACKEND": "storages.backends.s3.S3ManifestStaticStorage",
            "OPTIONS": {
                "bucket_name": AWS_STORAGE_BUCKET_NAME,
                "region_name": AWS_S3_REGION_NAME,
                "signature_version": "s3v4",
                "addressing_style": "virtual",
                "location": "static",
                "custom_domain": S3_CUSTOM_DOMAIN,

                "default_acl": None,
                "querystring_auth": False,

                # Long-lived immutable cache (safe because filenames are content-hashed)
                "object_parameters": {"CacheControl": "max-age=31536000, public, immutable"},
                "file_overwrite": True,
            },
        },
    }

else:
    # ---- Local development / no S3 ----
    STATIC_URL  = "/static/"
    # where collectstatic will put files
    STATIC_ROOT = Path(os.getenv("STATIC_ROOT", PROJECT_ROOT / "static")).resolve()

    MEDIA_URL   = "/media/"
    MEDIA_ROOT  = Path(os.getenv("MEDIA_ROOT", PROJECT_ROOT / "media")).resolve()

# =============================================================================
# Uploads / Forms
# =============================================================================
DATA_UPLOAD_MAX_MEMORY_SIZE = 150 * 1024 * 1024  # 150MB
FILE_UPLOAD_MAX_MEMORY_SIZE = 150 * 1024 * 1024  # 150MB
DATA_UPLOAD_MAX_NUMBER_FIELDS = 10_000
MAX_FILE_SIZE = 50 * 1024 * 1024  # 50MB
DATA_UPLOAD_MAX_NUMBER_FILES = 150

# =============================================================================
# Crispy Forms
# =============================================================================
CRISPY_ALLOWED_TEMPLATE_PACKS = ("tailwind",)
CRISPY_TEMPLATE_PACK = "tailwind"

# =============================================================================
# Defaults
# =============================================================================
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# =============================================================================
# Elasticsearch (via django_elasticsearch_dsl)
# =============================================================================

# Connection
ELASTICSEARCH_URL = os.getenv("ELASTICSEARCH_URL", "http://localhost:9200")  
# Tip: Use "https://" in production with TLS

ELASTICSEARCH_DSL = {
    "default": {
        "hosts": [ELASTICSEARCH_URL],
    }
}

# Index names
ES_INDEX_ANALYSIS_HISTORY = "analysis_history"    # stores History/analysis documents
ES_INDEX_KNOWLEDGE_META   = "knowledge_docs"      # top-level Knowledge metadata
ES_INDEX_CHAT             = "chat_history"        # chat logs + QA traces
ES_INDEX_KNOWLEDGE_CHUNKS = "knowledge_chunks"    # chunked knowledge embeddings

# Index topology
ES_SHARDS           = 1       # default shard count
ES_REPLICAS         = 0       # replica count (increase in prod clusters)
ES_REFRESH_INTERVAL = "1s"    # refresh interval (index visibility latency)

# Request defaults
ES_REQUEST_TIMEOUT = 20  # seconds

# === SimpleUI Settings for Invatex ===

# Theme and branding
SIMPLEUI_DEFAULT_THEME = 'admin.lte.css'
SIMPLEUI_HOME_TITLE = 'Invatex AI System'
SIMPLEUI_LOGO = '/static/img/logo.png'
SIMPLEUI_FAVICON = '/static/img/favicon.ico'
SIMPLEUI_HOME_ICON = 'fa fa-home'

# Home page modules
SIMPLEUI_HOME_INFO = False
SIMPLEUI_HOME_QUICK = True
SIMPLEUI_HOME_ACTION = True

# Offline mode & analytics
SIMPLEUI_STATIC_OFFLINE = True
SIMPLEUI_ANALYSIS = True
SIMPLEUI_DEFAULT_ICON = True
SIMPLEUI_LOADING = True

# Optional: keep Django’s system apps in the menu
SIMPLEUI_CONFIG = {
    'system_keep': True,

    # === Custom Menu Layout ===
    'menus': [
        {
            'name': 'API',
            'icon': 'fas fa-plug',
            'models': [
                {'app': 'api', 'name': 'API Endpoints', 'icon': 'fa fa-link'},
                {
                    'name': 'Swagger UI',
                    'icon': 'fab fa-swagger',
                    'url': '/api/schema/swagger-ui/',
                    'newTab': True
                },
                {
                    'name': 'ReDoc',
                    'icon': 'fa fa-book',
                    'url': '/api/schema/redoc/',
                    'newTab': True
                },
                {
                    'name': 'Raw Schema',
                    'icon': 'fa fa-code',
                    'url': '/api/schema/',
                    'newTab': True
                },
                {
                    'name': 'Test Endpoint',
                    'icon': 'fa fa-vial',
                    'url': '/api/test/',
                    'newTab': True
                },
                {
                    "name": "Avatar Builder",
                    "icon": "fa-solid fa-wand-magic-sparkles",
                    "url": "/static/js/build.loader.js",
                    "newTab": True,
                }
            ]
        }
    ]
}

# =============================================================================
# Temp / Logs
# =============================================================================
LOG_DIR = Path(os.getenv("LOG_DIR", PROJECT_ROOT / "temp" / "logs"))
AUDIO_DIR = Path(os.getenv("AUDIO_DIR", PROJECT_ROOT / "temp" / "audio"))
LOG_DIR.mkdir(parents=True, exist_ok=True)
AUDIO_DIR.mkdir(parents=True, exist_ok=True)

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "terminal_like": {
            "format": "[{levelname}] {asctime} {module}.{name}: {message}",
            "style": "{",
            "datefmt": "%Y-%m-%d %H:%M:%S",
        }
    },
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "terminal_like"},
        "rotating_file": {
            "class": "logging.handlers.RotatingFileHandler",
            "filename": str(LOG_DIR / "server.log"),
            "maxBytes": 1024 * 1024,
            "backupCount": 10,
            "encoding": "utf-8",
            "formatter": "terminal_like",
        },
    },
    "root": {"handlers": ["console", "rotating_file"], "level": "INFO"},
    "loggers": {
        "amqp": {"level": "WARNING", "handlers": ["console", "rotating_file"], "propagate": False},
        "kombu": {"level": "WARNING", "handlers": ["console", "rotating_file"], "propagate": False},
        "http_protocol.daphne.http_protocol": {"level": "WARNING", "handlers": ["console", "rotating_file"], "propagate": False},
        "ws_protocol.daphne.ws_protocol": {"level": "WARNING", "handlers": ["console", "rotating_file"], "propagate": False},
        "httpx": {"level": "WARNING", "handlers": ["console", "rotating_file"], "propagate": False},
        "httpcore": {"level": "WARNING", "handlers": ["console", "rotating_file"], "propagate": False},
        "openai": {"level": "WARNING", "handlers": ["console", "rotating_file"], "propagate": False},
    },
}

# =============================================================================
# Security (tighten when not DEBUG)
# =============================================================================
if not DEBUG:
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_BROWSER_XSS_FILTER = True
    SECURE_CONTENT_TYPE_NOSNIFF = True

    # HSTS: enable when you are fully on HTTPS
    SECURE_HSTS_SECONDS = env_int("SECURE_HSTS_SECONDS", 0)  # set >0 when on HTTPS
    SECURE_HSTS_INCLUDE_SUBDOMAINS = env_bool("SECURE_HSTS_INCLUDE_SUBDOMAINS", False)
    SECURE_HSTS_PRELOAD = env_bool("SECURE_HSTS_PRELOAD", False)

    SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"

    # Guardrails for production misconfigurations
    if SECRET_KEY == "insecure-dev-key":
        logging.warning("[SECURITY] Using development SECRET_KEY in production!")
    if "*" in ALLOWED_HOSTS:
        logging.warning("[SECURITY] ALLOWED_HOSTS contains '*' in production.")
