"""Test settings: a fixed pepper, a fresh signing key, Turnstile off, SQLite in memory
unless DATABASE_URL points at Postgres."""

import os

os.environ.setdefault("ACCOUNTS_SECRET_KEY", "test-only-not-secret")

from accounts.signing import paserk_secret  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

from .settings import *  # noqa: E402, F403
from .settings import DATABASES  # noqa: E402

if DATABASES["default"]["ENGINE"].endswith("sqlite3"):
    DATABASES["default"] = {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}

ACCOUNTS_PEPPER = "test-pepper-test-pepper-test-pepper-0123456789"  # noqa: S105
# A fresh key for each test run. Tests that rotate keys override this setting.
ACCOUNTS_SIGNING_KEYS = paserk_secret(Ed25519PrivateKey.generate())
ACCOUNTS_TURNSTILE_REQUIRED = False
ACCOUNTS_TURNSTILE_SECRET = ""
