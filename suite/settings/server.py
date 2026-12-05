"""Server, NAS or Docker install.

The database comes from DATABASE_URL (Postgres or SQLite). Without it, SQLite in
the data folder is used, so a single container with one volume works out of the box.
"""

import dj_database_url

from suite.paths import data_dir
from suite.secret_key import load_or_create_secret_key

from .base import *  # noqa: F403
from .base import env_bool, env_list, env_str

DATA_DIR = data_dir()

SECRET_KEY = load_or_create_secret_key(DATA_DIR)
MEDIA_ROOT = DATA_DIR / "media"
SUITE_BACKUP_DIR = DATA_DIR / "backups"
SUITE_CLOUD_BACKUP_CONFIG = DATA_DIR / "cloud-backup.json"  # holds storage keys: 0600
SUITE_EMAIL_CONFIG = DATA_DIR / "email.json"  # holds the mail password: 0600
SUITE_DAILY_STATE = DATA_DIR / "daily.json"  # when the daily jobs last ran
SUITE_ACCOUNTS_DIR = DATA_DIR / "orvel-account"  # only used if SUITE_ACCOUNTS_URL is set
DEBUG = env_bool("SUITE_DEBUG", default=False)
ALLOWED_HOSTS = env_list("SUITE_ALLOWED_HOSTS")
CSRF_TRUSTED_ORIGINS = env_list("SUITE_CSRF_TRUSTED_ORIGINS")

DATABASES = {
    "default": dj_database_url.parse(
        env_str("DATABASE_URL") or f"sqlite:///{DATA_DIR / 'db.sqlite3'}",
        conn_max_age=60,
        conn_health_checks=True,
    )
}

# Cookies only over HTTPS unless explicitly turned off (e.g. a LAN test box).
SESSION_COOKIE_SECURE = env_bool("SUITE_SECURE_COOKIES", default=True)
CSRF_COOKIE_SECURE = SESSION_COOKIE_SECURE

# Behind a reverse proxy that handles HTTPS (Caddy, Traefik, nginx): trust the
# scheme and client address it passes on, so secure cookies and the sign-in
# lockout work per visitor rather than per proxy.
if env_bool("SUITE_BEHIND_PROXY", default=False):
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    AXES_IPWARE_PROXY_COUNT = 1
    AXES_IPWARE_META_PRECEDENCE_ORDER = ["HTTP_X_FORWARDED_FOR", "REMOTE_ADDR"]
