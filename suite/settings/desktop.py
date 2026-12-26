"""Desktop install: SQLite in the user-data folder, reachable from this computer only.

In team mode (`team.json` in the data folder, made by the Owner's "Team mode"
page) the database is the business's own Postgres instead; see core.team.
"""

import os

from core import team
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
SUITE_ACCOUNTS_DIR = DATA_DIR / "orvel-account"  # device keys and tokens (core.orvel_account)
# Orvel's accounts server. SUITE_ACCOUNTS_URL="" in the environment: local-only.
# The server's key ships in core/account_keys/production.pub.
SUITE_ACCOUNTS_URL = os.environ.get("SUITE_ACCOUNTS_URL", "https://accounts.ariv24.com")
SUITE_UPDATE_STATE = DATA_DIR / "update.json"  # the newest version seen (core.updates)
# Asked once a day for the newest version number. SUITE_UPDATE_URL="": never.
SUITE_UPDATE_URL = os.environ.get("SUITE_UPDATE_URL", "https://orvel.ariv24.com/version.json")
DEBUG = env_bool("SUITE_DEBUG", default=False)

# The desktop app is only ever reached from this computer.
ALLOWED_HOSTS = ["127.0.0.1", "localhost"]

SUITE_TEAM_DIR = DATA_DIR  # where team.json goes
SUITE_TEAM = team.load_config(DATA_DIR)  # None: this computer's own database

if SUITE_TEAM:
    # Everyone connects as their own database login (core.team_login); the
    # settings hold only the gate login. Sessions stay on this computer.
    DATABASES = {"default": team.database_settings(SUITE_TEAM)}
    globals().update(team.other_settings(DATA_DIR))
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": DATA_DIR / "db.sqlite3",
        }
    }

# Static files are served from the source folders (whitenoise finders); no collectstatic.
STATIC_ROOT = None
