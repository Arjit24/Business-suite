"""Settings shared by every environment.

Environment modules (desktop, server, test) import everything from here and
then set SECRET_KEY, DEBUG, ALLOWED_HOSTS and DATABASES themselves.
"""

import os
from datetime import timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent.parent


def env_str(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    return value if value not in (None, "") else default


def env_bool(name: str, default: bool = False) -> bool:
    value = env_str(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def env_list(name: str, default: list[str] | None = None) -> list[str]:
    value = env_str(name)
    if value is None:
        return list(default or [])
    return [item.strip() for item in value.split(",") if item.strip()]


DEBUG = False

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "axes",
    # Suite apps
    "core",
    "contacts",
    "dbaudit",  # the database's own rules and change log (Postgres only)
    "filestore",  # uploads kept in the database in team mode (core.storage)
    "guide",  # the getting-started checklist on the dashboard
    # Switchable modules: always installed, switched on per business (core.modules)
    "modules.crm",
    "modules.orders",
    "modules.inventory",
    "modules.projects",
    "modules.expenses",
    "modules.appointments",
    "modules.people",
    "modules.leave",
    "modules.reports",
    # Plugins: country- or trade-specific add-ons, switched on the same way
    "plugins.india_gst",
]

AUTH_USER_MODEL = "core.User"

# --- Sign-in --------------------------------------------------------------

# Every view needs login (LoginRequiredMiddleware) unless it is marked
# @login_not_required AND listed here. The core.E002 system check enforces both.
PUBLIC_URL_NAMES = [
    "login",
    "two_factor",  # the code step of signing in (core.two_factor)
    # Forgotten passwords (core.accounts): emailed link, its page, and the
    # Owner's recovery key. None of them says whether an account exists.
    "password_forgot",
    "password_reset_confirm",
    "password_recover",
    "setup",  # first run only; answers 404 once setup is complete (core.setup)
    "healthz",
    "business_logo",  # core.logo: the business's logo, shown on the sign-in and booking pages
    "admin:login",  # Django marks it public; it shows the same sign-in form
    # The booking page for customers (modules.appointments.public): 404 while the
    # module or online booking is off; a booking is reached only by its secret link.
    "appointments:book",
    "appointments:book_service",
    "appointments:booking",
    "appointments:booking_cancel",
]

# Until a business and an Owner exist, every page redirects to the setup wizard.
SUITE_REQUIRE_SETUP = True

# The public download page (website/), linked from the sign-in page and the sidebar.
# Empty hides the link.
SUITE_WEBSITE_URL = os.environ.get("SUITE_WEBSITE_URL", "https://orvel.ariv24.com/")

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "home"
LOGOUT_REDIRECT_URL = "login"

AUTHENTICATION_BACKENDS = [
    "axes.backends.AxesStandaloneBackend",  # blocks locked-out sign-ins first
    "django.contrib.auth.backends.ModelBackend",
]

# In the database, except in team mode (core.team.other_settings: files on this computer).
SESSION_ENGINE = "django.contrib.sessions.backends.db"

# Sign out after this long without activity. Each request restarts the clock.
SESSION_COOKIE_AGE = int(os.environ.get("SUITE_SESSION_IDLE_MINUTES") or 120) * 60
SESSION_SAVE_EVERY_REQUEST = True

# Lockout (django-axes): 5 wrong passwords for one username from one address
# locks that pair for 15 minutes. Counting per username+address (not address
# alone) means one person's typos can't lock out a whole office behind one router.
AXES_FAILURE_LIMIT = 5
AXES_COOLOFF_TIME = timedelta(minutes=15)
AXES_LOCKOUT_PARAMETERS = [["username", "ip_address"]]
AXES_USERNAME_CALLABLE = "core.auth.lockout_username"
AXES_RESET_ON_SUCCESS = True
AXES_LOCKOUT_TEMPLATE = "registration/locked_out.html"

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",  # static files, before sign-in checks
    "django.contrib.sessions.middleware.SessionMiddleware",
    "core.team_login.TeamLoginMiddleware",  # team mode: the person's own database login
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "core.user_keys.UserKeysMiddleware",  # the person's opened keys (People's HR data)
    "core.setup.SetupRequiredMiddleware",  # new install: everything goes to /setup/
    "django.contrib.auth.middleware.LoginRequiredMiddleware",
    "core.two_factor.RequireTwoFactorMiddleware",  # when Owners require two-step sign-in
    "core.accounts.RequirePasswordChangeMiddleware",  # after a temporary password
    "core.account_middleware.AccountMiddleware",  # Orvel account: enrol, read-only, revoked
    "core.modules.ModuleGuardMiddleware",  # 404 for modules that are switched off
    "core.audit.AuditContextMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    # Must stay last.
    "axes.middleware.AxesMiddleware",
]

ROOT_URLCONF = "suite.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "core.context_processors.suite",
                "core.account_middleware.banner",
                "core.updates.banner",
            ],
        },
    },
]

WSGI_APPLICATION = "suite.wsgi.application"
ASGI_APPLICATION = "suite.asgi.application"

# Argon2 first; the others only verify old hashes and upgrade them on next login.
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2SHA1PasswordHasher",
    "django.contrib.auth.hashers.ScryptPasswordHasher",
]

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
    # Team mode: a password also opens the person's database login, where
    # two-step sign-in doesn't help, so it must be long (core.passwords).
    {"NAME": "core.passwords.TeamModeLengthValidator"},
]

LANGUAGE_CODE = "en"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
# Serve straight from STATICFILES_DIRS, so the desktop app needs no collectstatic.
WHITENOISE_USE_FINDERS = True

# Uploaded files (product pictures, receipts, staff documents). Desktop and
# server settings put the media folder in the data folder. core.storage keeps
# them there, or in the database in team mode (Postgres); see its docstring.
# Product pictures are served by filestore.views.media, which needs sign-in.
MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"
STORAGES = {
    "default": {"BACKEND": "core.storage.SuiteStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
SUITE_FILE_STORAGE = os.environ.get("SUITE_FILE_STORAGE") or "auto"  # auto, disk or database
SUITE_FILE_CACHE_DIR = None  # default: file-cache beside MEDIA_ROOT
SUITE_FILE_CACHE_MAX_BYTES = 500 * 1024 * 1024

# Backups (core.backup). Desktop and server settings put them in the data folder.
SUITE_BACKUP_DIR = BASE_DIR / "backups"
SUITE_BACKUP_KEEP = 7  # automatic backups kept
SUITE_CLOUD_BACKUP_CONFIG = BASE_DIR / "cloud-backup.json"  # set in desktop/server settings
SUITE_EMAIL_CONFIG = BASE_DIR / "email.json"  # set in desktop/server settings
SUITE_DAILY_STATE = BASE_DIR / "daily.json"  # set in desktop/server settings
# Newer versions (core.updates). Empty: never check (servers, Docker, tests);
# the desktop app sets Orvel's own address.
SUITE_UPDATE_URL = ""
SUITE_UPDATE_STATE = BASE_DIR / "update.json"  # set in desktop settings
# Team mode (core.team): desktop settings set the folder for team.json and,
# when it's there, the team database. None: not available / not in use.
SUITE_TEAM_DIR = None
SUITE_TEAM = None

# Orvel accounts (core.orvel_account): the accounts server. Empty means
# local-only (no account checks): the default here, for servers, Docker and
# tests; the desktop app sets Orvel's own. SUITE_ACCOUNTS_KEYS names a folder
# of extra trusted public keys (a self-hosted server); SUITE_ACCOUNTS_DIR is
# where this computer keeps device keys and tokens (desktop/server settings:
# the data folder's orvel-account/).
SUITE_ACCOUNTS_URL = env_str("SUITE_ACCOUNTS_URL", "")
SUITE_ACCOUNTS_KEYS = env_str("SUITE_ACCOUNTS_KEYS", "")
SUITE_ACCOUNTS_DIR = None

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

X_FRAME_OPTIONS = "DENY"
SESSION_COOKIE_HTTPONLY = True
