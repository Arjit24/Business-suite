"""Test settings: a fixed pepper, a fresh signing key, Turnstile off, SQLite in memory
unless DATABASE_URL points at Postgres."""

from accounts.signing import paserk_secret
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .settings import *  # noqa: E402, F403
from .settings import DATABASES

if DATABASES["default"]["ENGINE"].endswith("sqlite3"):
    DATABASES["default"] = {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}

ACCOUNTS_PEPPER = "test-pepper-test-pepper-test-pepper-0123456789"  # noqa: S105
# A fresh key for each test run. Tests that rotate keys override this setting.
ACCOUNTS_SIGNING_KEYS = paserk_secret(Ed25519PrivateKey.generate())
ACCOUNTS_TURNSTILE_REQUIRED = False
ACCOUNTS_TURNSTILE_SECRET = ""
ACCOUNTS_TURNSTILE_SITE_KEY = ""
ACCOUNTS_SECURE_COOKIES = True  # as deployed: __Host- cookies, Secure
CSRF_COOKIE_SECURE = True
CSRF_COOKIE_NAME = "__Host-csrftoken"
