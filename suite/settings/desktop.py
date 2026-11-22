"""Single-computer install: SQLite, local-only, served on 127.0.0.1."""

from .base import *  # noqa: F403
from .base import BASE_DIR, env_bool, require_secret_key

SECRET_KEY = require_secret_key()
DEBUG = env_bool("SUITE_DEBUG", default=False)

# The desktop app is only ever reached from this computer.
ALLOWED_HOSTS = ["127.0.0.1", "localhost"]

# Step 2 moves the database into the OS user-data folder.
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
    }
}
