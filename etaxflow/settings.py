"""Django settings for etaxflow project.

Modularized via ``etaxflow.config.*`` builders to keep database, storage,
security, and DGII/signing boundaries crisp and testable.
"""

import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

from etaxflow.config.database import build_databases_config
from etaxflow.config.dgii import build_dgii_settings
from etaxflow.config.env import env_bool, env_csv, env_int
from etaxflow.config.storage import build_storage_settings

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent

DEBUG = env_bool("DEBUG", "True")

_raw_secret = os.getenv("SECRET_KEY", "").strip()
if not DEBUG:
    if not _raw_secret or _raw_secret in {
        "django-insecure-dev-key",
        "replace-me-with-secure-key",
    }:
        raise ImproperlyConfigured(
            "SECRET_KEY must be set to a non-default value when DEBUG=false."
        )
    SECRET_KEY = _raw_secret
else:
    SECRET_KEY = _raw_secret or "django-insecure-dev-key"

ALLOWED_HOSTS = env_csv("ALLOWED_HOSTS", "localhost,127.0.0.1")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "core",
    "organizations",
    "contacts",
    "documents",
    "invoicing",
    "fiscal",
    "ecf",
    "audit",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "etaxflow.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "etaxflow.wsgi.application"

# Database & cache
DATABASES = build_databases_config(base_dir=BASE_DIR, debug=DEBUG)

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "etaxflow-default",
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

# Static & media storage
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_URL = "/media/"
MEDIA_ROOT = os.getenv("MEDIA_ROOT", str(BASE_DIR / "media"))
globals().update(build_storage_settings(debug=DEBUG))

# HTTPS / proxy settings (TLS terminated at edge: Cloud Run, Caddy/VPS, or Render)
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
CSRF_TRUSTED_ORIGINS = env_csv("CSRF_TRUSTED_ORIGINS")
SECURE_SSL_REDIRECT = env_bool("SECURE_SSL_REDIRECT", "false")
SESSION_COOKIE_SECURE = env_bool("SESSION_COOKIE_SECURE", "false" if DEBUG else "true")
CSRF_COOKIE_SECURE = env_bool("CSRF_COOKIE_SECURE", "false" if DEBUG else "true")
SECURE_HSTS_SECONDS = env_int("SECURE_HSTS_SECONDS", "0")
SECURE_HSTS_INCLUDE_SUBDOMAINS = env_bool("SECURE_HSTS_INCLUDE_SUBDOMAINS", "false")
SECURE_HSTS_PRELOAD = env_bool("SECURE_HSTS_PRELOAD", "false")
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"

# DGII service-contract, signing placeholder, and lab-admin flags
globals().update(build_dgii_settings(debug=DEBUG))

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
