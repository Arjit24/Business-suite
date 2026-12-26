"""Test settings: SQLite in memory by default, Postgres when DATABASE_URL is set (CI)."""

import tempfile
from pathlib import Path

import dj_database_url

from .base import *  # noqa: F403
from .base import env_str

SECRET_KEY = "test-only-not-secret"  # noqa: S105
DEBUG = False
ALLOWED_HOSTS = ["testserver", "localhost", "127.0.0.1"]

# CI sets DATABASE_URL to an empty string for the SQLite run, so treat "" as unset.
DATABASES = {"default": dj_database_url.parse(env_str("DATABASE_URL") or "sqlite://:memory:")}
if DATABASES["default"]["ENGINE"] == "django.db.backends.postgresql":
    # Team mode's backend: the same as Django's until a test signs someone in
    # as their own database login (core.team_login).
    DATABASES["default"]["ENGINE"] = "core.db_backends.team"

# Team mode derives database passwords with Argon2id; cheap settings keep tests quick.
SUITE_TEAM_KDF = {"time_cost": 1, "memory_cost": 256, "parallelism": 1}

# Fast hashing keeps the test suite quick; real settings use the secure hashers.
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

# Most tests start from an empty database; the setup redirect would send every
# request to /setup/. core/tests/test_setup.py and the acceptance test turn it on.
SUITE_REQUIRE_SETUP = False
SUITE_HOOKS_RAISE = True  # a failing plugin hook fails the test instead of being skipped

# Uploads go to a throwaway folder.
MEDIA_ROOT = Path(tempfile.mkdtemp(prefix="suite-test-media-"))
SUITE_FILE_CACHE_DIR = Path(tempfile.mkdtemp(prefix="suite-test-file-cache-"))

# Static files are served from the source folders (whitenoise finders); no collectstatic.
STATIC_ROOT = None
SUITE_BACKUP_DIR = Path(tempfile.mkdtemp(prefix="suite-test-backups-"))
SUITE_CLOUD_BACKUP_CONFIG = SUITE_BACKUP_DIR / "cloud-backup.json"
SUITE_EMAIL_CONFIG = SUITE_BACKUP_DIR / "email.json"
SUITE_DAILY_STATE = SUITE_BACKUP_DIR / "daily.json"
SUITE_UPDATE_STATE = SUITE_BACKUP_DIR / "update.json"
SUITE_ACCOUNTS_URL = ""  # local-only; tests opt in with core.testing.FakeAccountsServer
SUITE_ACCOUNTS_KEYS = ""
SUITE_ACCOUNTS_DIR = SUITE_BACKUP_DIR / "orvel-account"
SUITE_EMAIL_USE_DJANGO_BACKEND = True  # Django's test runner keeps mail in memory
