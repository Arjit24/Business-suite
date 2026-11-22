"""Server, NAS or Docker install: database from DATABASE_URL (SQLite or Postgres)."""

import dj_database_url
from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F403
from .base import env_bool, env_list, env_str, require_secret_key

SECRET_KEY = require_secret_key()
DEBUG = env_bool("SUITE_DEBUG", default=False)
ALLOWED_HOSTS = env_list("SUITE_ALLOWED_HOSTS")
CSRF_TRUSTED_ORIGINS = env_list("SUITE_CSRF_TRUSTED_ORIGINS")

if not env_str("DATABASE_URL"):
    raise ImproperlyConfigured("Set DATABASE_URL, e.g. postgres://user:pass@host:5432/suite.")
DATABASES = {"default": dj_database_url.config(conn_max_age=60, conn_health_checks=True)}

# Cookies only over HTTPS unless explicitly turned off (e.g. a LAN test box).
SESSION_COOKIE_SECURE = env_bool("SUITE_SECURE_COOKIES", default=True)
CSRF_COOKIE_SECURE = SESSION_COOKIE_SECURE
