"""Settings for the Orvel accounts server.

Everything secret comes from the environment, never from the repository or the database:

- ``ACCOUNTS_PEPPER``: the HMAC key for business and member numbers (at least 32 bytes of
  randomness, any text). Losing it means no number can be checked any more.
- ``ACCOUNTS_SIGNING_KEYS``: Ed25519 signing keys as PASERK ``k4.secret.…`` strings, separated
  by spaces or new lines, oldest first; the last one signs new tokens. Make one with
  ``manage.py make_signing_key``.
- ``DATABASE_URL``: Postgres in production; a local SQLite file if unset.

The server keeps no personal data: no names, emails or IP addresses. Rate limits are counted
in memory and access is not logged (see ``accounts.log``).
"""

import os
import secrets
from pathlib import Path

import dj_database_url

BASE_DIR = Path(__file__).resolve().parent.parent


def env_flag(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def env_int(name: str, default: int) -> int:
    value = os.environ.get(name, "").strip()
    return int(value) if value else default


DEBUG = env_flag("ACCOUNTS_DEBUG")

# Signs the Owner pages' short-lived sign-in cookie (accounts.owner) and CSRF tokens. Without
# one, a random key per process: a restart then signs Owners out of the website, nothing more.
SECRET_KEY = os.environ.get("ACCOUNTS_SECRET_KEY") or secrets.token_urlsafe(50)

ALLOWED_HOSTS = [
    h.strip()
    for h in os.environ.get("ACCOUNTS_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
    if h.strip()
]

INSTALLED_APPS = ["accounts"]
APPEND_SLASH = False

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    # For the Owner pages' forms only: the JSON API and /new are csrf_exempt (they carry a
    # number or a signature, or need none).
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "server.urls"
WSGI_APPLICATION = "server.wsgi.application"
# Only for the web pages (accounts.pages, accounts.owner); the API is JSON. No context
# processors: no request data, cookies or users reach the templates beyond what the view
# passes (and the CSRF token, which Django always adds).
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "APP_DIRS": True,
        "OPTIONS": {"context_processors": []},
    }
]

# An empty DATABASE_URL (as CI sets for its SQLite run) means the local SQLite file too.
DATABASES = {
    "default": dj_database_url.parse(
        os.environ.get("DATABASE_URL") or f"sqlite:///{BASE_DIR / 'accounts.sqlite3'}",
        conn_max_age=60,
    )
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

USE_TZ = True
TIME_ZONE = "UTC"
USE_I18N = False

# Behind Cloudflare: HTTPS is ended there and at Caddy (step 2).
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "no-referrer"
X_FRAME_OPTIONS = "DENY"
SECURE_HSTS_SECONDS = env_int("ACCOUNTS_HSTS_SECONDS", 0)  # set when deployed (step 2)
SECURE_SSL_REDIRECT = env_flag("ACCOUNTS_SSL_REDIRECT")  # Cloudflare redirects already
# Cookies exist only on the Owner pages: a signed sign-in cookie (business id and time, see
# accounts.owner) and Django's CSRF token. No sessions table. Both are Secure, HttpOnly and
# SameSite=Strict, with the __Host- prefix when Secure.
ACCOUNTS_SECURE_COOKIES = env_flag("ACCOUNTS_SECURE_COOKIES", default=not DEBUG)
CSRF_COOKIE_SECURE = ACCOUNTS_SECURE_COOKIES
CSRF_COOKIE_HTTPONLY = True
CSRF_COOKIE_SAMESITE = "Strict"
CSRF_COOKIE_NAME = "__Host-csrftoken" if ACCOUNTS_SECURE_COOKIES else "csrftoken"
CSRF_FAILURE_VIEW = "accounts.owner.csrf_failure"
# Owner pages: signed out after this long without a page, and after this long in any case.
ACCOUNTS_OWNER_IDLE_SECONDS = env_int("ACCOUNTS_OWNER_IDLE_SECONDS", 30 * 60)
ACCOUNTS_OWNER_MAX_SECONDS = env_int("ACCOUNTS_OWNER_MAX_SECONDS", 8 * 3600)
# The public website, linked from the sign-in page ("read about Orvel"); empty: no link.
ACCOUNTS_WEBSITE_URL = os.environ.get("ACCOUNTS_WEBSITE_URL", "")
DATA_UPLOAD_MAX_MEMORY_SIZE = 64 * 1024  # requests are small JSON

# --- Accounts -------------------------------------------------------------------------

ACCOUNTS_PEPPER = os.environ.get("ACCOUNTS_PEPPER", "")
ACCOUNTS_SIGNING_KEYS = os.environ.get("ACCOUNTS_SIGNING_KEYS", "")

# Token lifetimes, carried in each token so they can change without an app update.
ACCOUNTS_SYNC_DAYS = env_int("ACCOUNTS_SYNC_DAYS", 2)
ACCOUNTS_READ_ONLY_DAYS = env_int("ACCOUNTS_READ_ONLY_DAYS", 14)
ACCOUNTS_CHALLENGE_SECONDS = 300

# Cloudflare Turnstile on business creation. The secret is required unless switched off.
ACCOUNTS_TURNSTILE_REQUIRED = env_flag("ACCOUNTS_TURNSTILE_REQUIRED", default=True)
ACCOUNTS_TURNSTILE_SECRET = os.environ.get("ACCOUNTS_TURNSTILE_SECRET", "")
# The public site key for the widget on /new (accounts.pages).
ACCOUNTS_TURNSTILE_SITE_KEY = os.environ.get("ACCOUNTS_TURNSTILE_SITE_KEY", "")
ACCOUNTS_TURNSTILE_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"

# Where the visitor's address comes from, for rate limits only (never stored or logged).
# Behind Cloudflare that's its CF-Connecting-IP header; empty means REMOTE_ADDR.
ACCOUNTS_CLIENT_IP_HEADER = os.environ.get("ACCOUNTS_CLIENT_IP_HEADER", "HTTP_CF_CONNECTING_IP")

# Per-address limits, counted in memory: (requests, seconds) per kind of request.
ACCOUNTS_RATE_LIMITS = {
    "create_business": (5, 3600),
    "number": (10, 60),  # anything that takes a business or member number
    "challenge": (60, 60),
    "token": (60, 60),
    "owner": (120, 60),
    "sign_in": (10, 60),  # the Owner pages' sign-in, as "number" for the API
    "keys": (120, 60),
}
# Failed tries per number (or device), kept in the database: after this many, each further
# try waits twice as long as the last, up to an hour.
ACCOUNTS_FAILURES_BEFORE_DELAY = 5
ACCOUNTS_MAX_DELAY_SECONDS = 3600

# --- Logging: no IP addresses, no request bodies, no access log -------------------------

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"private": {"()": "accounts.log.DropPrivateData"}},
    "formatters": {"private": {"()": "accounts.log.PrivateFormatter"}},
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "filters": ["private"],
            "formatter": "private",
        }
    },
    "root": {"handlers": ["console"], "level": "WARNING"},
    "loggers": {
        # The development server's access log names the visitor; keep it quiet.
        "django.server": {"handlers": [], "level": "CRITICAL", "propagate": False},
        "django.request": {"handlers": ["console"], "level": "ERROR", "propagate": False},
    },
}
