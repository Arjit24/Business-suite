"""Where the email and cloud-backup settings live: one place to ask.

A single-computer install (and a server) keeps each in a JSON file in the
data folder, readable only by this user (SUITE_EMAIL_CONFIG,
SUITE_CLOUD_BACKUP_CONFIG), as before. In team mode they live in the shared
database (core.models.SharedSetting), so every computer of the team uses the
same ones, and the database decides who may read them (core/db_access.py):

- the mail password and the storage keys (`secret`) only Owners' logins;
- the cloud-backup row only Owners' logins;
- the email row's plain settings (server, who it's from, the reminder
  choices) everyone, since pages that email show them and the daily jobs
  need them.

Callers see one dict per kind, as the files always held. `load` leaves the
secret keys out when the login running it may not read them; `can_read_secrets`
says whether it may.
"""

import json
import os
from dataclasses import dataclass
from pathlib import Path

from django.conf import settings
from django.db import connection


@dataclass(frozen=True)
class Kind:
    setting: str  # the Django setting naming the file
    secret: frozenset[str] = frozenset()  # keys kept in the `secret` column
    status: frozenset[str] = frozenset()  # keys the app notes as it works


KINDS = {
    "email": Kind("SUITE_EMAIL_CONFIG", secret=frozenset({"password"})),
    "cloud_backup": Kind(
        "SUITE_CLOUD_BACKUP_CONFIG",
        secret=frozenset({"secret_key", "key"}),
        status=frozenset({"last"}),
    ),
}


def in_database() -> bool:
    """Team mode: the settings are the team's, in the database."""
    from core import team

    return team.is_on()


# --- files (single-computer installs) --------------------------------------------------


def file_path(name: str) -> Path:
    return Path(getattr(settings, KINDS[name].setting))


def _read_file(name: str) -> dict:
    try:
        return json.loads(file_path(name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_file(name: str, config: dict) -> None:
    path = file_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(config, handle, indent=2)
    os.replace(temporary, path)


# --- the database (team mode) ------------------------------------------------------------


def split(name: str, config: dict) -> dict:
    """The model's columns for a settings dict."""
    kind = KINDS[name]
    return {
        "value": {k: v for k, v in config.items() if k not in kind.secret | kind.status},
        "secret": {k: v for k, v in config.items() if k in kind.secret},
        "status": {k: v for k, v in config.items() if k in kind.status},
    }


def can_read_secrets(using=None) -> bool:
    """May the login running this read the `secret` column? Always outside
    team mode, and on SQLite (no logins there)."""
    if not in_database():
        return True
    from django.db import connections

    from core.models import SharedSetting

    conn = connections[using] if using else connection
    if conn.vendor != "postgresql":
        return True
    with conn.cursor() as cursor:
        cursor.execute(
            "SELECT has_column_privilege(%s, 'secret', 'SELECT')",
            [SharedSetting._meta.db_table],
        )
        return bool(cursor.fetchone()[0])


def _read_row(name: str) -> dict:
    from core.models import SharedSetting

    fields = ["value", "status"] + (["secret"] if can_read_secrets() else [])
    row = SharedSetting.objects.filter(name=name).values(*fields).first()
    if row is None:
        return {}
    return {**row["value"], **row.get("secret", {}), **row["status"]}


def _write_row(name: str, config: dict) -> None:
    from core.models import SharedSetting

    columns = split(name, config)
    row = SharedSetting.objects.filter(name=name).first()
    if row is None:
        SharedSetting.objects.create(name=name, **columns)
        return
    changed = [field for field, value in columns.items() if getattr(row, field) != value]
    for field in changed:
        setattr(row, field, columns[field])
    if changed:
        row.save(update_fields=[*changed, "updated_at"])


# --- what callers use --------------------------------------------------------------------


def load(name: str) -> dict:
    """The settings of kind `name` ({} when not set up). In team mode the
    secret keys are missing for a login that can't read them."""
    return _read_row(name) if in_database() else _read_file(name)


def save(name: str, config: dict) -> None:
    if in_database():
        _write_row(name, config)
    else:
        _write_file(name, config)


def save_status(name: str, config: dict) -> None:
    """Save only what the app noted (e.g. the last cloud backup), keeping the
    settings as they are."""
    if not in_database():
        _write_file(name, config)
        return
    from core.models import SharedSetting

    status = split(name, config)["status"]
    SharedSetting.objects.filter(name=name).update(status=status)


def delete(name: str) -> None:
    if in_database():
        from core.models import SharedSetting

        row = SharedSetting.objects.filter(name=name).first()
        if row is not None:
            row.delete()
    else:
        file_path(name).unlink(missing_ok=True)


def copy_files_into(using: str) -> list[str]:
    """Moving into team mode: put this computer's settings files into the team
    database (connection `using`). The files stay where they are, used again
    if this computer leaves team mode. Returns the kinds copied."""
    from core.models import SharedSetting

    rows = [
        SharedSetting(name=name, **split(name, config))
        for name in KINDS
        if (config := _read_file(name))
    ]
    # The team database's tables were just made (settings aren't in backups):
    # plain inserts, recorded by the move's own audit entry.
    SharedSetting.objects.using(using).bulk_create(rows)
    return [row.name for row in rows]
