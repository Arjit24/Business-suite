"""Single-computer install: SQLite in the user-data folder, reachable from this computer only."""

from suite.paths import data_dir
from suite.secret_key import load_or_create_secret_key

from .base import *  # noqa: F403
from .base import env_bool

DATA_DIR = data_dir()

SECRET_KEY = load_or_create_secret_key(DATA_DIR)
MEDIA_ROOT = DATA_DIR / "media"
SUITE_BACKUP_DIR = DATA_DIR / "backups"
SUITE_CLOUD_BACKUP_CONFIG = DATA_DIR / "cloud-backup.json"  # holds storage keys: 0600
SUITE_EMAIL_CONFIG = DATA_DIR / "email.json"  # holds the mail password: 0600
SUITE_DAILY_STATE = DATA_DIR / "daily.json"  # when the daily jobs last ran
DEBUG = env_bool("SUITE_DEBUG", default=False)

# The desktop app is only ever reached from this computer.
ALLOWED_HOSTS = ["127.0.0.1", "localhost"]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": DATA_DIR / "db.sqlite3",
    }
}

# Static files are served from the source folders (whitenoise finders); no collectstatic.
STATIC_ROOT = None
