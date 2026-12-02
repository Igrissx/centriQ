"""Configuración principal de Django, DRF, PostgreSQL y Celery para CentriQ."""
from __future__ import annotations

import os
from datetime import timedelta
from pathlib import Path

from celery.schedules import crontab
from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

BASE_DIR: Path = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _leer_booleano(nombre: str, defecto: bool = False) -> bool:
    valor = os.getenv(nombre)
    if valor is None:
        return defecto
    return valor.strip().lower() in {"1", "true", "si", "sí", "yes", "on"}


def _leer_lista(nombre: str, defecto: str = "") -> list[str]:
    crudo = os.getenv(nombre, defecto)
    return [item.strip() for item in crudo.split(",") if item.strip()]


# Fail-closed por defecto: DEBUG debe habilitarse explícitamente en .env local
DEBUG: bool = _leer_booleano("DJANGO_DEBUG", defecto=False)

SECRET_KEY: str = os.getenv("DJANGO_SECRET_KEY", "").strip()
if not SECRET_KEY:
    raise ImproperlyConfigured(
        "La variable de entorno DJANGO_SECRET_KEY es obligatoria (configúrala en .env)."
    )

CENTRIQ_HMAC_QR_CLAVE: str = os.getenv("CENTRIQ_HMAC_QR_CLAVE", "").strip()
if not CENTRIQ_HMAC_QR_CLAVE:
    raise ImproperlyConfigured(
        "La variable de entorno CENTRIQ_HMAC_QR_CLAVE es obligatoria (configúrala en .env)."
    )

ALLOWED_HOSTS: list[str] = _leer_lista("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1")

# =============================================================================
# Aplicaciones Instaladas
# =============================================================================
INSTALLED_APPS: list[str] = [
    # Núcleo Django
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # Terceros
    "rest_framework",
    "rest_framework_simplejwt",
    "rest_framework_simplejwt.token_blacklist",
    "corsheaders",
    "django_celery_beat",
    # Aplicaciones de dominio CentriQ (100% español)
    "aplicaciones.cuentas.apps.CuentasConfig",
    "aplicaciones.contratos.apps.ContratosConfig",
    "aplicaciones.operaciones.apps.OperacionesConfig",
    "aplicaciones.rondas.apps.RondasConfig",
    "aplicaciones.notificaciones.apps.NotificacionesConfig",
]

MIDDLEWARE: list[str] = [
    "django.middleware.security.SecurityMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF: str = "nucleo.urls"

TEMPLATES: list[dict[str, object]] = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "plantillas"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION: str = "nucleo.wsgi.application"
ASGI_APPLICATION: str = "nucleo.asgi.application"

# =============================================================================
# Base de Datos (PostgreSQL por defecto; SQLite opcional solo para pruebas locales)
# =============================================================================
DB_ENGINE: str = os.getenv("DB_ENGINE", "postgresql").strip().lower()

if DB_ENGINE == "sqlite":
    DATABASES: dict[str, dict[str, object]] = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.getenv("DB_NAME", "centriq_db"),
            "USER": os.getenv("DB_USER", "centriq_user"),
            "PASSWORD": os.getenv("DB_PASSWORD", ""),
            "HOST": os.getenv("DB_HOST", "127.0.0.1"),
            "PORT": os.getenv("DB_PORT", "5432"),
            "CONN_MAX_AGE": 60,
            "ATOMIC_REQUESTS": False,
        }
    }

# =============================================================================
# Autenticación y Usuarios
# =============================================================================
AUTH_USER_MODEL: str = "cuentas.Usuario"
LOGIN_URL: str = "/cuentas/ingresar/"

AUTH_PASSWORD_VALIDATORS: list[dict[str, str]] = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 10}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# =============================================================================
# Internacionalización
# =============================================================================
LANGUAGE_CODE: str = "es-cl"
TIME_ZONE: str = os.getenv("DJANGO_TIME_ZONE", "America/Santiago")
USE_I18N: bool = True
USE_TZ: bool = True

# =============================================================================
# Archivos Estáticos y Multimedia
# =============================================================================
STATIC_URL: str = "/estaticos/"
STATICFILES_DIRS: list[Path] = [BASE_DIR / "estaticos"]
STATIC_ROOT: Path = BASE_DIR / "estaticos_compilados"

MEDIA_URL: str = "/media/"
MEDIA_ROOT: Path = BASE_DIR / "media"

DEFAULT_AUTO_FIELD: str = "django.db.models.BigAutoField"

# =============================================================================
# Django REST Framework + SimpleJWT (API Móvil Offline-First)
# =============================================================================
REST_FRAMEWORK: dict[str, object] = {
    "DEFAULT_AUTHENTICATION_CLASSES": (
        "rest_framework_simplejwt.authentication.JWTAuthentication",
        "rest_framework.authentication.SessionAuthentication",
    ),
    "DEFAULT_PERMISSION_CLASSES": (
        "rest_framework.permissions.IsAuthenticated",
    ),
    "DEFAULT_THROTTLE_CLASSES": (
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
    ),
    "DEFAULT_THROTTLE_RATES": {
        "anon": "20/minute",
        "user": "120/minute",
    },
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 50,
    "DATETIME_FORMAT": "%Y-%m-%dT%H:%M:%S%z",
}

SIMPLE_JWT: dict[str, object] = {
    "ACCESS_TOKEN_LIFETIME": timedelta(hours=12),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=7),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "AUTH_HEADER_TYPES": ("Bearer",),
}

# =============================================================================
# CORS, CSRF y Seguridad Web (HTMX + PWA)
# =============================================================================
CORS_ALLOWED_ORIGINS: list[str] = _leer_lista(
    "CORS_ALLOWED_ORIGINS", "http://localhost:8000,http://127.0.0.1:8000"
)
CORS_ALLOW_CREDENTIALS: bool = True
CSRF_TRUSTED_ORIGINS: list[str] = _leer_lista(
    "CSRF_TRUSTED_ORIGINS", "http://localhost:8000,http://127.0.0.1:8000"
)

SESSION_COOKIE_HTTPONLY = True
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"

if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_SSL_REDIRECT = _leer_booleano("DJANGO_SECURE_SSL_REDIRECT", defecto=True)
    SECURE_HSTS_SECONDS = 31536000
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True

# =============================================================================
# Parámetros Operativos CentriQ (Sincronización Offline y Evidencias)
# =============================================================================
CENTRIQ_URL_BASE: str = os.getenv("CENTRIQ_URL_BASE", "http://localhost:8000").rstrip("/")
CENTRIQ_MAX_ITEMS_LOTE_SINCRONIZACION: int = int(
    os.getenv("CENTRIQ_MAX_ITEMS_LOTE_SINCRONIZACION", "200")
)
CENTRIQ_MAX_BYTES_EVIDENCIA: int = int(
    os.getenv("CENTRIQ_MAX_BYTES_EVIDENCIA", str(2 * 1024 * 1024))
)
CENTRIQ_MAX_BYTES_AUDIO: int = int(
    os.getenv("CENTRIQ_MAX_BYTES_AUDIO", str(3 * 1024 * 1024))
)
CENTRIQ_MAX_FOTOS_POR_NOVEDAD: int = int(
    os.getenv("CENTRIQ_MAX_FOTOS_POR_NOVEDAD", "5")
)
# Límite de carga en memoria suficiente para lotes JSON+Base64 con múltiples fotos y audio
DATA_UPLOAD_MAX_MEMORY_SIZE: int = int(
    os.getenv("DJANGO_DATA_UPLOAD_MAX_MEMORY_SIZE", str(15 * 1024 * 1024))
)
CENTRIQ_DESFASE_FUTURO_MAX_MINUTOS: int = int(
    os.getenv("CENTRIQ_DESFASE_FUTURO_MAX_MINUTOS", "5")
)
CENTRIQ_DESFASE_PASADO_MAX_HORAS: int = int(
    os.getenv("CENTRIQ_DESFASE_PASADO_MAX_HORAS", "72")
)

# =============================================================================
# Celery + Redis (Alertas de Atrasos, Vencimiento de Contratos y Correos)
# =============================================================================
CELERY_BROKER_URL: str = os.getenv("CELERY_BROKER_URL", "redis://127.0.0.1:6379/0")
CELERY_RESULT_BACKEND: str = os.getenv("CELERY_RESULT_BACKEND", "redis://127.0.0.1:6379/1")
CELERY_ACCEPT_CONTENT: list[str] = ["json"]
CELERY_TASK_SERIALIZER: str = "json"
CELERY_RESULT_SERIALIZER: str = "json"
CELERY_TIMEZONE: str = TIME_ZONE
CELERY_BEAT_SCHEDULER: str = "django_celery_beat.schedulers:DatabaseScheduler"
CELERY_BEAT_SCHEDULE: dict[str, dict[str, object]] = {
    "verificar-rondas-atrasadas-cada-5-min": {
        "task": "notificaciones.verificar_rondas_atrasadas",
        "schedule": crontab(minute="*/5"),
    },
    "verificar-vencimiento-contratos-diario": {
        "task": "notificaciones.verificar_vencimiento_contratos",
        "schedule": crontab(hour=8, minute=0),
    },
}

# =============================================================================
# Correo Transaccional
# =============================================================================
EMAIL_BACKEND: str = os.getenv(
    "EMAIL_BACKEND", "django.core.mail.backends.console.EmailBackend"
)
EMAIL_HOST: str = os.getenv("EMAIL_HOST", "localhost")
EMAIL_PORT: int = int(os.getenv("EMAIL_PORT", "587"))
EMAIL_USE_TLS: bool = _leer_booleano("EMAIL_USE_TLS", defecto=True)
EMAIL_HOST_USER: str = os.getenv("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD: str = os.getenv("EMAIL_HOST_PASSWORD", "")
DEFAULT_FROM_EMAIL: str = os.getenv(
    "DEFAULT_FROM_EMAIL", "CentriQ <notificaciones@centriq.cl>"
)
