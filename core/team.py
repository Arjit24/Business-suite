"""Team mode: this install uses one Postgres database the business owns.

`team.json` in the data folder says which database (host, port, name) and
holds the gate login, whose only right is to look up how a person signs in
(core.team_login). It never holds a password with any other right. Each
person connects as their own login; the Owner's admin connection string is
kept on their computer only encrypted under their password (core.team_admin),
never in the clear, a log, the audit log or an export.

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
SESSIONS_DIR = "sessions"  # team mode keeps sign-ins on this computer, not in the database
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


# --- team.json -------------------------------------------------------------------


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


def save_config(data_dir, target: Target, *, gate_role="", gate_password="", business="") -> dict:
    """Write team.json (owner-only): where the database is, and the gate login."""
    config = {
        "host": target.host,
        "port": target.port,
        "name": target.name,
        "gate_role": gate_role,
        "gate_password": gate_password,  # can only call orvel_gate.login_info
        "business": business,  # shown on the sign-in page, which can't read the database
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
    config_path(data_dir).unlink(missing_ok=True)
    (Path(data_dir) / "team-admin.json").unlink(missing_ok=True)  # core.team_admin.FILE_NAME


def database_settings(config: dict) -> dict:
    """Django's DATABASES["default"] for team mode: the gate login. Requests
    by a signed-in person use their own login (core.db_backends.team)."""
    return {
        "ENGINE": "core.db_backends.team",
        "HOST": config["host"],
        "PORT": int(config.get("port") or DEFAULT_PORT),
        "NAME": config["name"],
        "USER": config.get("gate_role") or "",
        "PASSWORD": config.get("gate_password") or "",
        # Opening a TLS connection to a far-away server is slow; keep it open
        # and check it before reuse, so a dropped connection is replaced.
        "CONN_MAX_AGE": 300,
        "CONN_HEALTH_CHECKS": True,
        "OPTIONS": connect_options(config["host"], config.get("options")),
    }


def other_settings(data_dir) -> dict:
    """Settings that change in team mode, besides the database.

    - Sessions are files on this computer: the shared database must not hold
      anything that would let one person act as another.
    - django-axes counts failed sign-ins in memory (the gate login can't
      write to the database before anyone is signed in).
    - Signing in goes through the person's database login (core.team_auth).
    """
    sessions = Path(data_dir) / SESSIONS_DIR
    sessions.mkdir(mode=0o700, exist_ok=True)
    return {
        "SESSION_ENGINE": "django.contrib.sessions.backends.file",
        "SESSION_FILE_PATH": str(sessions),
        "AXES_HANDLER": "axes.handlers.cache.AxesCacheHandler",
        "AUTHENTICATION_BACKENDS": [
            "axes.backends.AxesStandaloneBackend",
            "core.team_auth.TeamBackend",
        ],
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


@dataclass
class Moved:
    """What moving in did: the backup saved first, and the temporary passwords
    everyone but the Owner who moved got (shown once, never stored)."""

    backup: Path
    temporary: dict = field(default_factory=dict, repr=False)  # username -> password


def move_in(target: Target, data_dir, *, user, password: str) -> Moved:
    """Copy this install's data into an empty team database, then switch to it.

    Uses the backup path: a backup of the current data is saved first (it is
    also what gets loaded), the team database gets the same tables through
    migrations, the gate login and everyone's own login are made, and the
    backup's records are loaded in one transaction. Nothing switches over if
    anything fails.

    `user` is the Owner moving in and `password` their Orvel password (checked
    by the caller): it makes their database login and encrypts the admin
    connection on this computer (core.team_admin). Nobody else's password is
    known here, so every other active person gets a temporary one, which they
    change at their next sign-in.
    """
    from django.contrib.auth.hashers import make_password
    from django.core.management import call_command
    from django.db import DatabaseError, transaction

    from core import accounts, audit, backup, shared_settings, storage, team_admin, team_roles
    from core.models import AuditEntry, User

    found = probe(target)
    if not found.can_move_in:
        raise TeamError("That database isn't empty. Use a new, empty database to move in.")
    if not found.can_create:
        raise TeamError(
            "That login can't create tables. Use the database owner's connection string."
        )
    people = list(User.objects.filter(is_active=True).only("pk", "username"))
    temporary = {
        person.get_username(): accounts.temporary_password()
        for person in people
        if person.pk != user.pk
    }
    saved = backup.save_backup(BEFORE_TEAM_PREFIX)
    try:
        with (
            _team_connection(target) as team,
            tempfile.TemporaryDirectory() as work,
            zipfile.ZipFile(saved) as archive,
        ):
            data_path = archive.extract(backup.DATA, work)
            call_command("migrate", database=team.alias, interactive=False, verbosity=0)
            gate, gate_password = team_roles.install(target)
            for person in people:
                team_roles.put_login(
                    target,
                    username=person.get_username(),
                    user_pk=person.pk,
                    password=temporary.get(person.get_username(), password),
                )
            with transaction.atomic(using=team.alias):
                backup._empty_backed_up_tables(team)
                call_command("loaddata", data_path, database=team.alias, verbosity=0)
                # Uploads go into the team database too, so every computer can open
                # them; this computer keeps its own copies (core.storage).
                storage.add_files(backup.media_members(archive), using=team.alias)
                # The email and cloud-backup settings become the team's.
                carried = shared_settings.copy_files_into(team.alias)
                for username, temp in temporary.items():
                    User.objects.using(team.alias).filter(username=username).update(
                        password=make_password(temp), must_change_password=True
                    )
                # The move goes in the audit log here and in the team database.
                entry = audit.record(
                    AuditEntry.Action.UPDATE,
                    object_type="team_mode",
                    object_label=f"Moved the data to the team database {target.where}",
                    changes={
                        "database": target.where,
                        "backup": saved.name,
                        "temporary_passwords": sorted(temporary),
                        "settings": carried,
                    },
                    user=user,
                )
                entry._state.adding = True  # a new row in the team database
                entry.save(using=team.alias, force_insert=True)
            # Everyone's roles are in now: their logins' groups follow them.
            with _connect(target) as conn:
                team_roles.grant_tables(conn, target.name)
    except DatabaseError as error:
        raise TeamError(_friendly(error, target)) from None
    team_admin.wrap(target, password, username=user.get_username())
    save_config(
        data_dir,
        target,
        gate_role=gate,
        gate_password=gate_password,
        business=found.business or _business_name(),
    )
    return Moved(saved, temporary)


def _business_name() -> str:
    from core.models import BusinessProfile

    found = BusinessProfile.objects.only("name").first()
    return found.name if found else ""


def join(target: Target, data_dir) -> Probe:
    """Use a database that already holds an Orvel business. This computer's own
    data stays in its folder, unused until team mode is switched off. The
    connection string is used once, to read the gate login, and not kept:
    an Owner can keep it here later, under their password (Team mode page)."""
    from core import team_roles

    found = probe(target)
    if found.state != ORVEL or not found.has_business:
        raise TeamError("That database doesn't hold an Orvel business.")
    if found.newer_migrations:
        raise TeamError(
            "That business is on a newer version of Orvel. Update Orvel on this computer first."
        )
    try:
        gate, gate_password = team_roles.read_gate(target)
    except team_roles.RoleError as error:
        raise TeamError(str(error)) from None
    except Exception as error:  # noqa: BLE001 - e.g. a database from before step 6
        raise TeamError(_friendly(error, target)) from None
    save_config(
        data_dir, target, gate_role=gate, gate_password=gate_password, business=found.business
    )
    return found


def same_database(target: Target, config: dict) -> bool:
    return (target.host, target.port, target.name) == (
        config.get("host"),
        int(config.get("port") or DEFAULT_PORT),
        config.get("name"),
    )


def leave(data_dir) -> None:
    """Back to this computer's own data. The team database is left as it is."""
    remove_config(data_dir)
