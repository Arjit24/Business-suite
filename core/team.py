"""Team mode: this install uses one Postgres database the business owns.

`team.json` in the data folder says which database (host, port, name and the
gate login of Phase 7 step 6). It never holds a password with rights. Until
step 6, the Owner's admin connection string lives in the system keychain
(`keyring`), never in a file, a log, the audit log or an export.

Settings (`suite.settings.desktop`) read this module before Django is set up,
so only the standard library is imported at the top; anything that needs
Django is imported inside the function that uses it.

Without `team.json` nothing changes: the desktop app uses SQLite as before.
"""

import contextlib
import ipaddress
import json
import os
import statistics
import tempfile
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

CONFIG_NAME = "team.json"
KEYRING_SERVICE = "Orvel team database"
DEFAULT_PORT = 5432
SLOW_MS = 80  # round trips slower than this make every page feel slow
MIN_SERVER_VERSION = 140000  # Django 5.2 needs PostgreSQL 14 or newer
CONNECT_TIMEOUT = 10
TEAM_ALIAS = "orvel_team"  # the temporary connection used while moving data in
BEFORE_TEAM_PREFIX = "before-team-"


class TeamError(Exception):
    """Team mode can't be set up or used; the message is safe to show."""


# --- the connection string ----------------------------------------------------


@dataclass(frozen=True)
class Target:
    """A database to connect to. `password` is never shown, logged or saved to a file."""

    host: str
    port: int
    name: str
    user: str
    password: str = field(repr=False)
    options: dict = field(default_factory=dict, compare=False)

    @property
    def where(self) -> str:
        """Host and database name, safe to show and to write in the audit log."""
        port = "" if self.port == DEFAULT_PORT else f":{self.port}"
        return f"{self.host}{port}/{self.name}"


def parse(text: str) -> Target:
    """Read a provider's connection string, as pasted.

    Accepts `postgresql://user:password@host[:port]/db[?options]`, also with
    `psql '…'` around it (Neon's "copy snippet" gives that).
    """
    text = (text or "").strip()
    if text.startswith("psql "):
        text = text[len("psql ") :].strip()
    text = text.strip("'\"")
    if not text:
        raise TeamError("Paste the connection string from your database provider.")
    parts = urlsplit(text)
    if parts.scheme not in ("postgres", "postgresql"):
        raise TeamError(
            "That isn't a PostgreSQL connection string: it should start with postgresql://"
        )
    try:
        port = parts.port or DEFAULT_PORT
    except ValueError:
        raise TeamError("The port in that connection string isn't a number.") from None
    name = unquote(parts.path.lstrip("/"))
    user = unquote(parts.username or "")
    password = unquote(parts.password or "")
    if not parts.hostname or not name or not user:
        raise TeamError(
            "That connection string is missing the server, the database name or the user."
        )
    if not password:
        raise TeamError("That connection string has no password. Copy it again with the password.")
    query = {key: values[-1] for key, values in parse_qs(parts.query).items()}
    # Kept: what the provider needs to reach the right database. Everything about
    # certificates is ours to decide (see connect_options), so sslmode is dropped.
    options = {k: v for k, v in query.items() if k in ("channel_binding", "options")}
    return Target(parts.hostname, port, name, user, password, options)


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def connect_options(host: str, extra: dict | None = None) -> dict:
    """libpq options: TLS with the server's name and certificate checked
    (certifi's authorities, bundled with the app), except for a database on
    this computer itself."""
    options = {"connect_timeout": CONNECT_TIMEOUT, "application_name": "Orvel"}
    if is_loopback(host):
        options["sslmode"] = "prefer"
    else:
        import certifi

        options["sslmode"] = "verify-full"
        options["sslrootcert"] = certifi.where()
    options.update(extra or {})
    return options


# --- team.json and the keychain ------------------------------------------------


def config_path(data_dir) -> Path:
    return Path(data_dir) / CONFIG_NAME


def load_config(data_dir) -> dict | None:
    """The team settings, or None when this install isn't in team mode."""
    try:
        config = json.loads(config_path(data_dir).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise TeamError(f"{CONFIG_NAME} in the data folder can't be read: {error}") from None
    if not isinstance(config, dict) or not config.get("host") or not config.get("name"):
        raise TeamError(f"{CONFIG_NAME} in the data folder is missing the host or database name.")
    return config


def save_config(data_dir, target: Target) -> dict:
    """Write team.json (owner-only): where the database is, never a password."""
    config = {
        "host": target.host,
        "port": target.port,
        "name": target.name,
        "gate_role": "",  # Phase 7 step 6 fills this in
        "options": {k: v for k, v in target.options.items() if k == "channel_binding"},
    }
    path = config_path(data_dir)
    partial = path.with_suffix(".json.part")
    fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(config, handle, indent=2)
    os.replace(partial, path)
    return config


def remove_config(data_dir) -> None:
    config = load_config(data_dir)
    if config:
        forget_secret(config)
    config_path(data_dir).unlink(missing_ok=True)


def _keyring_name(config: dict) -> str:
    return f"{config['host']}:{config.get('port') or DEFAULT_PORT}/{config['name']}"


def store_secret(target: Target) -> None:
    """Keep the admin login in the system keychain. Step 6 replaces this with a
    copy wrapped by the Owner's password."""
    import keyring
    from keyring.errors import KeyringError

    config = {"host": target.host, "port": target.port, "name": target.name}
    try:
        keyring.set_password(
            KEYRING_SERVICE,
            _keyring_name(config),
            json.dumps({"user": target.user, "password": target.password}),
        )
    except KeyringError:
        raise TeamError(
            "This computer's keychain didn't accept the database login. "
            "Unlock the keychain and try again."
        ) from None


def load_secret(config: dict) -> tuple[str, str] | None:
    """(user, password) from the keychain, or None when it has none."""
    try:
        import keyring

        stored = keyring.get_password(KEYRING_SERVICE, _keyring_name(config))
        if not stored:
            return None
        found = json.loads(stored)
        return found["user"], found["password"]
    except Exception:  # a broken keychain means "no login here"
        return None


def forget_secret(config: dict) -> None:
    with contextlib.suppress(Exception):
        import keyring

        keyring.delete_password(KEYRING_SERVICE, _keyring_name(config))


def database_settings(config: dict) -> dict:
    """Django's DATABASES["default"] for team mode."""
    login = load_secret(config)
    user, password = login if login else (config.get("gate_role") or "", "")
    return {
        "ENGINE": "django.db.backends.postgresql",
        "HOST": config["host"],
        "PORT": int(config.get("port") or DEFAULT_PORT),
        "NAME": config["name"],
        "USER": user,
        "PASSWORD": password,
        # Opening a TLS connection to a far-away server is slow; keep it open
        # and check it before reuse, so a dropped connection is replaced.
        "CONN_MAX_AGE": 300,
        "CONN_HEALTH_CHECKS": True,
        "OPTIONS": connect_options(config["host"], config.get("options")),
    }


def is_on() -> bool:
    """Is this install running on a team database?"""
    from django.conf import settings

    return bool(getattr(settings, "SUITE_TEAM", None))


def is_available() -> bool:
    """Can this install use team mode? Only the desktop app (servers use DATABASE_URL)."""
    from django.conf import settings

    return bool(getattr(settings, "SUITE_TEAM_DIR", None))


def restart_needed() -> bool:
    """team.json changed since the app started: it uses the new setting after a restart."""
    from django.conf import settings

    try:
        saved = load_config(settings.SUITE_TEAM_DIR) if is_available() else None
    except TeamError:
        saved = None
    return bool(saved) != is_on()


# --- testing a database ---------------------------------------------------------

EMPTY, ORVEL, OTHER = "empty", "orvel", "other"


@dataclass
class Probe:
    """What testing a connection found."""

    target: Target
    round_trip_ms: float
    server_version: str
    state: str  # EMPTY, ORVEL or OTHER
    business: str = ""
    can_create: bool = True
    has_business: bool = False
    newer_migrations: bool = False  # made by a newer Orvel than this one
    tables: int = 0

    @property
    def slow(self) -> bool:
        return self.round_trip_ms > SLOW_MS

    @property
    def can_move_in(self) -> bool:
        """Empty, or Orvel's tables with no business yet (a move that didn't finish)."""
        return self.state == EMPTY or (self.state == ORVEL and not self.has_business)


def _friendly(error: Exception, target: Target) -> str:
    text = str(error).replace(target.password, "…") if target.password else str(error)
    lower = text.lower()
    if "password authentication failed" in lower or "authentication failed" in lower:
        return "The database refused the user name or password. Copy the connection string again."
    if "does not exist" in lower and "database" in lower:
        return f"There's no database called {target.name} on that server."
    if "certificate" in lower or "ssl" in lower:
        return (
            "The database's certificate couldn't be checked, so the connection wasn't trusted. "
            "Neon works as it is; with another provider, check it offers a certificate from a "
            "public authority."
        )
    if "timeout" in lower or "could not translate host" in lower or "connection refused" in lower:
        return (
            "Couldn't reach the database server. Check this computer is online and the "
            "connection string is complete."
        )
    return f"Couldn't connect: {text.strip().splitlines()[0] if text.strip() else 'unknown error'}"


def _connect(target: Target):
    import psycopg

    try:
        return psycopg.connect(
            host=target.host,
            port=target.port,
            dbname=target.name,
            user=target.user,
            password=target.password,
            autocommit=True,
            **connect_options(target.host, target.options),
        )
    except psycopg.Error as error:
        raise TeamError(_friendly(error, target)) from None


def measure(cursor, times=5) -> float:
    """The median time of a trivial query, in milliseconds."""
    samples = []
    for _ in range(times):
        start = time.perf_counter()
        cursor.execute("SELECT 1")
        cursor.fetchone()
        samples.append((time.perf_counter() - start) * 1000)
    return round(statistics.median(samples), 1)


def _newer_migrations(applied) -> bool:
    from django.db.migrations.loader import MigrationLoader

    loader = MigrationLoader(None, ignore_no_migrations=True)
    known = set(loader.disk_migrations)
    return any((app, name) not in known and app in loader.migrated_apps for app, name in applied)


def probe(target: Target) -> Probe:
    """Connect, time it, and say whether the database is empty, Orvel's, or other."""
    import psycopg

    with _connect(target) as conn, conn.cursor() as cursor:
        try:
            if conn.info.server_version < MIN_SERVER_VERSION:
                raise TeamError(
                    "That server runs an old PostgreSQL. Orvel needs version 14 or newer."
                )
            round_trip = measure(cursor)
            cursor.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = current_schema()"
            )
            tables = {row[0] for row in cursor.fetchall()}
            cursor.execute("SELECT has_schema_privilege(current_schema(), 'CREATE')")
            can_create = bool(cursor.fetchone()[0])
            found = Probe(
                target=target,
                round_trip_ms=round_trip,
                server_version=str(conn.info.parameter_status("server_version") or ""),
                state=EMPTY if not tables else OTHER,
                can_create=can_create,
                tables=len(tables),
            )
            if {"django_migrations", "core_businessprofile"} <= tables:
                found.state = ORVEL
                cursor.execute("SELECT name FROM core_businessprofile LIMIT 1")
                row = cursor.fetchone()
                found.has_business = row is not None
                found.business = row[0] if row else ""
                cursor.execute("SELECT app, name FROM django_migrations")
                found.newer_migrations = _newer_migrations(cursor.fetchall())
            return found
        except psycopg.Error as error:
            raise TeamError(_friendly(error, target)) from None


# --- moving in ------------------------------------------------------------------


@contextlib.contextmanager
def _team_connection(target: Target):
    """A temporary Django connection to the team database, next to this
    install's own. It is registered for this thread only, never in settings."""
    from django.db import DEFAULT_DB_ALIAS, connections
    from django.db.utils import load_backend

    settings_dict = {
        "ENGINE": "django.db.backends.postgresql",
        "HOST": target.host,
        "PORT": target.port,
        "NAME": target.name,
        "USER": target.user,
        "PASSWORD": target.password,
        "OPTIONS": connect_options(target.host, target.options),
    }
    configured = connections.configure_settings(
        {DEFAULT_DB_ALIAS: connections.settings[DEFAULT_DB_ALIAS], TEAM_ALIAS: settings_dict}
    )[TEAM_ALIAS]
    wrapper = load_backend(configured["ENGINE"]).DatabaseWrapper(configured, TEAM_ALIAS)
    setattr(connections._connections, TEAM_ALIAS, wrapper)
    try:
        yield wrapper
    finally:
        with contextlib.suppress(Exception):
            wrapper.close()
        with contextlib.suppress(AttributeError):
            delattr(connections._connections, TEAM_ALIAS)


def move_in(target: Target, data_dir, *, user=None) -> Path:
    """Copy this install's data into an empty team database, then switch to it.

    Uses the backup path: a backup of the current data is saved first (it is
    also what gets loaded), the team database gets the same tables through
    migrations, and the backup's records are loaded in one transaction.
    Returns the backup. Nothing switches over if anything fails.
    """
    from django.core.management import call_command
    from django.db import DatabaseError, transaction

    from core import audit, backup
    from core.models import AuditEntry

    found = probe(target)
    if not found.can_move_in:
        raise TeamError("That database isn't empty. Use a new, empty database to move in.")
    if not found.can_create:
        raise TeamError(
            "That login can't create tables. Use the database owner's connection string."
        )
    saved = backup.save_backup(BEFORE_TEAM_PREFIX)
    try:
        with (
            _team_connection(target) as team,
            tempfile.TemporaryDirectory() as work,
            zipfile.ZipFile(saved) as archive,
        ):
            data_path = archive.extract(backup.DATA, work)
            call_command("migrate", database=team.alias, interactive=False, verbosity=0)
            with transaction.atomic(using=team.alias):
                backup._empty_backed_up_tables(team)
                call_command("loaddata", data_path, database=team.alias, verbosity=0)
                # The move goes in the audit log here and in the team database.
                entry = audit.record(
                    AuditEntry.Action.UPDATE,
                    object_type="team_mode",
                    object_label=f"Moved the data to the team database {target.where}",
                    changes={"database": target.where, "backup": saved.name},
                    user=user,
                )
                entry._state.adding = True  # a new row in the team database
                entry.save(using=team.alias, force_insert=True)
    except DatabaseError as error:
        raise TeamError(_friendly(error, target)) from None
    store_secret(target)
    save_config(data_dir, target)
    return saved


def join(target: Target, data_dir) -> Probe:
    """Use a database that already holds an Orvel business. This computer's own
    data stays in its folder, unused until team mode is switched off."""
    found = probe(target)
    if found.state != ORVEL or not found.has_business:
        raise TeamError("That database doesn't hold an Orvel business.")
    if found.newer_migrations:
        raise TeamError(
            "That business is on a newer version of Orvel. Update Orvel on this computer first."
        )
    store_secret(target)
    save_config(data_dir, target)
    return found


def leave(data_dir) -> None:
    """Back to this computer's own data. The team database is left as it is."""
    remove_config(data_dir)
