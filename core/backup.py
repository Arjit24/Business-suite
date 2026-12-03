"""Backups, restore, and "export everything".

A backup is a .zip holding:

  manifest.json      format, app version, when, which database, applied migrations
  data.json          every record, as Django JSON (works on SQLite and Postgres)
  database.sqlite3   an exact copy of the database, when it is SQLite
  media/…            uploaded files (product pictures, receipts, staff documents),
                     wherever core.storage keeps them (media folder or database)
  tables/…           before-update copies on Postgres only: each table as it
                     stood, for putting data back by hand (not restorable here)

Restoring a backup that has `database.sqlite3` onto SQLite swaps the database
in place, then runs migrations, so a backup from an older version is brought
up to date. Otherwise the records in `data.json` replace the current ones in
one transaction; that needs the same version of the app that made it.

Before a restore, the current data is saved as `before-restore-….zip` in the
backup folder. Automatic backups (`auto-….zip`) are kept there too, the
newest SUITE_BACKUP_KEEP of them.
"""

import base64
import io
import json
import os
import shutil
import sqlite3
import tempfile
import time
import zipfile
from datetime import datetime
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.core.management import call_command
from django.core.management.color import no_style
from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection, connections, transaction
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.recorder import MigrationRecorder
from django.db.models.fields.files import FieldFile
from django.utils import timezone

from core import audit, dblock, storage
from core.exports import csv_text
from core.models import AuditEntry, JobRun

FORMAT_VERSION = 1
MANIFEST = "manifest.json"
DATA = "data.json"
SQLITE = "database.sqlite3"
MEDIA = "media/"
TABLES = "tables/"  # before-update copies of a Postgres database
AUTO_PREFIX = "auto-"
BEFORE_RESTORE_PREFIX = "before-restore-"
AUTO_INTERVAL = 24 * 60 * 60
AUTO_JOB = "auto_backup"  # its JobRun name in team mode
MAX_UNPACKED_BYTES = 4 * 1024**3
SQLITE_HEADER = b"SQLite format 3\x00"
# Rebuilt by migrate, or only meaningful on this computer.
DUMP_EXCLUDE = [
    "contenttypes",
    "auth.permission",
    "sessions",
    "admin.logentry",
    "axes",
    # The database's own change log stays with the database (Postgres only).
    "dbaudit",
    "filestore",  # the files themselves go in media/, so either storage can restore them
    # Team mode's email and cloud-backup settings hold passwords and storage
    # keys, and emails waiting to be sent: never in a backup (a restore keeps
    # the ones in use), as the files of a single-computer install never were.
    "core.sharedsetting",
    "core.outgoingemail",
]
NEVER_COPIED_TABLES = {"core_sharedsetting", "core_outgoingemail"}


class BackupError(Exception):
    """A backup can't be made or used; the message is safe to show."""


def backup_dir() -> Path:
    path = Path(settings.SUITE_BACKUP_DIR)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def is_sqlite() -> bool:
    return connection.vendor == "sqlite"


def _sqlite_path() -> str:
    return str(settings.DATABASES["default"]["NAME"])


def _app_version() -> str:
    from suite import __version__

    return __version__


def _applied_migrations() -> list[list[str]]:
    return sorted([app, name] for app, name in MigrationRecorder(connection).applied_migrations())


# --- making a backup --------------------------------------------------------


def _copy_sqlite(dest_path: str) -> None:
    """A consistent copy of the live SQLite database, safe while in use."""
    if connection.in_atomic_block:
        raise RuntimeError("Can't copy the database inside a transaction.")
    connection.ensure_connection()
    dest = sqlite3.connect(dest_path)
    try:
        connection.connection.backup(dest, pages=2000, sleep=0.05)
    finally:
        dest.close()


def _dump(path: str) -> None:
    call_command(
        "dumpdata",
        exclude=DUMP_EXCLUDE,
        natural_foreign=True,
        format="json",
        indent=0,
        output=path,
        verbosity=0,
    )


# What backups say in "app". Business Suite is the name before 0.3.0; its
# backups still restore.
APP_NAMES = ("Orvel", "Business Suite")


def write_backup(fileobj, *, business_name="") -> dict:
    """Write a backup .zip to an open binary file. Returns the manifest."""
    manifest = {
        "format": FORMAT_VERSION,
        "app": "Orvel",
        "version": _app_version(),
        "created": datetime.now().astimezone().isoformat(timespec="seconds"),
        "database": connection.vendor,
        "business": business_name,
        "migrations": _applied_migrations(),
    }
    with tempfile.TemporaryDirectory() as work:
        data_path = os.path.join(work, DATA)
        _dump(data_path)
        with zipfile.ZipFile(fileobj, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(MANIFEST, json.dumps(manifest, indent=2))
            archive.write(data_path, DATA)
            if is_sqlite() and os.path.isfile(_sqlite_path()):
                db_copy = os.path.join(work, SQLITE)
                _copy_sqlite(db_copy)
                archive.write(db_copy, SQLITE)
            for name in storage.all_files():
                with storage.open_file(name) as source, archive.open(MEDIA + name, "w") as dest:
                    shutil.copyfileobj(source, dest)
    return manifest


def _business_name() -> str:
    from core.models import BusinessProfile

    profile = BusinessProfile.objects.only("name").first()
    return profile.name if profile else ""


def save_backup(prefix: str) -> Path:
    """Write a backup into the backup folder; returns its path."""
    path = backup_dir() / f"{prefix}{_stamp()}.zip"
    partial = path.with_suffix(".zip.part")
    with open(partial, "wb") as handle:
        write_backup(handle, business_name=_business_name())
    os.replace(partial, path)
    return path


def snapshot_before_update(prefix="before-update-") -> Path | None:
    """Before migrations run: a backup made from the SQLite file alone. The code
    may already be newer than the tables, so records aren't read through
    models. Returns None when there is no SQLite database yet.

    On Postgres (team mode) every table is copied as it stands instead
    (`_snapshot_tables`)."""
    if connection.vendor == "postgresql":
        return _snapshot_tables(prefix)
    db_path = _sqlite_path()
    if not is_sqlite() or not os.path.isfile(db_path) or os.path.getsize(db_path) == 0:
        return None
    path = backup_dir() / f"{prefix}{_stamp()}.zip"
    with tempfile.TemporaryDirectory() as work:
        copy = os.path.join(work, SQLITE)
        source, dest = sqlite3.connect(db_path), sqlite3.connect(copy)
        try:
            source.backup(dest)
            try:
                migrations = sorted(
                    list(row) for row in dest.execute("SELECT app, name FROM django_migrations")
                )
            except sqlite3.DatabaseError:
                migrations = []
        finally:
            dest.close()
            source.close()
        manifest = {
            "format": FORMAT_VERSION,
            "app": "Orvel",
            "version": _app_version(),
            "created": datetime.now().astimezone().isoformat(timespec="seconds"),
            "database": "sqlite",
            "migrations": migrations,
            "note": "Made before an update; restore it on a desktop install.",
        }
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(MANIFEST, json.dumps(manifest, indent=2))
            archive.write(copy, SQLITE)
            _add_media(archive)
    return path


def _add_media(archive) -> None:
    media_root = Path(settings.MEDIA_ROOT)
    if media_root.is_dir():
        for file in sorted(media_root.rglob("*")):
            if file.is_file():
                archive.write(file, MEDIA + file.relative_to(media_root).as_posix())


class _RawEncoder(DjangoJSONEncoder):
    def default(self, o):
        if isinstance(o, bytes | memoryview):
            return {"base64": base64.b64encode(bytes(o)).decode("ascii")}
        return super().default(o)


def _snapshot_tables(prefix) -> Path | None:
    """Before migrations on Postgres: every table, row by row, as JSON
    (`tables/<name>.json`: {"columns": [...], "rows": [[...], ...]}), read in
    one consistent snapshot without going through models. The app can't
    restore this kind of copy; it's a last resort for putting data back by
    hand. Returns None when the database has no tables yet."""
    tables = sorted(connection.introspection.table_names())
    if not tables:
        return None
    # Not the shared settings' passwords and keys (see DUMP_EXCLUDE).
    tables = [t for t in tables if t not in NEVER_COPIED_TABLES]
    path = backup_dir() / f"{prefix}{_stamp()}.zip"
    partial = path.with_suffix(".zip.part")
    quote = connection.ops.quote_name
    with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED) as archive:
        outermost = not connection.in_atomic_block
        with transaction.atomic(), connection.cursor() as cursor:
            if outermost:  # one snapshot of all tables, even while others write
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            for table in tables:
                cursor.execute(f"SELECT * FROM {quote(table)}")  # noqa: S608 (introspected name)
                columns = [column.name for column in cursor.description]
                archive.writestr(
                    f"{TABLES}{table}.json",
                    json.dumps({"columns": columns, "rows": cursor.fetchall()}, cls=_RawEncoder),
                )
            migrations = _applied_migrations()
        manifest = {
            "format": FORMAT_VERSION,
            "app": "Orvel",
            "version": _app_version(),
            "created": datetime.now().astimezone().isoformat(timespec="seconds"),
            "database": "postgresql",
            "migrations": migrations,
            "note": "Made before an update of a shared database: a copy of every table, "
            "for putting data back by hand. The app can't restore it.",
        }
        archive.writestr(MANIFEST, json.dumps(manifest, indent=2))
        _add_media(archive)
    os.replace(partial, path)
    return path


def list_backups() -> list[dict]:
    """Backups in the backup folder, newest first."""
    found = []
    for path in backup_dir().glob("*.zip"):
        stat = path.stat()
        found.append(
            {
                "name": path.name,
                "path": path,
                "size": stat.st_size,
                "created": datetime.fromtimestamp(stat.st_mtime),
                "automatic": path.name.startswith(AUTO_PREFIX),
            }
        )
    return sorted(found, key=lambda b: b["created"], reverse=True)


def find_backup(name: str) -> Path | None:
    """The backup with this file name, if it is one of ours (no paths)."""
    return next((b["path"] for b in list_backups() if b["name"] == name), None)


def auto_backup(*, force=False) -> Path | None:
    """Take the automatic backup if the last one is over a day old, and keep
    only the newest SUITE_BACKUP_KEEP. Returns the new file, or None.

    A single-computer install looks at the backups in its folder. When the
    database is shared (team mode, Postgres), the last one is the business's,
    recorded in the database (`JobRun`) and checked under a lock, so one
    install a day takes it, into its own backup folder."""
    if dblock.shared():
        with dblock.held(AUTO_JOB) as got:
            if not got:
                return None  # another install is taking it right now
            last = JobRun.last(AUTO_JOB)
            if not force and last and (timezone.now() - last).total_seconds() < AUTO_INTERVAL:
                return None
            path = _save_auto()
            JobRun.record(AUTO_JOB, [path.name])
            return path
    automatic = [b for b in list_backups() if b["automatic"]]
    if (
        not force
        and automatic
        and time.time() - automatic[0]["created"].timestamp() < AUTO_INTERVAL
    ):
        return None
    return _save_auto()


def _save_auto() -> Path:
    path = save_backup(AUTO_PREFIX)
    for old in [b for b in list_backups() if b["automatic"]][settings.SUITE_BACKUP_KEEP :]:
        old["path"].unlink(missing_ok=True)
    return path


# --- restoring --------------------------------------------------------------


def _open(fileobj) -> tuple[zipfile.ZipFile, dict]:
    try:
        archive = zipfile.ZipFile(fileobj)
    except (zipfile.BadZipFile, OSError):
        raise BackupError("That file isn't a backup: it isn't a zip file.") from None
    names = set(archive.namelist())
    if any(name.startswith(TABLES) for name in names):
        raise BackupError(
            "This copy was made before a database update and can't be restored here. "
            "Ask for help to put data back from it."
        )
    if MANIFEST not in names or not names & {DATA, SQLITE}:
        raise BackupError("That file isn't a Orvel backup.")
    if sum(member.file_size for member in archive.infolist()) > MAX_UNPACKED_BYTES:
        raise BackupError("That backup is too large to restore here.")
    try:
        manifest = json.loads(archive.read(MANIFEST))
        version = int(manifest["format"])
    except (ValueError, TypeError, KeyError):
        raise BackupError("That file isn't a Orvel backup.") from None
    if manifest.get("app") not in APP_NAMES:
        raise BackupError("That file isn't a Orvel backup.")
    if version > FORMAT_VERSION:
        raise BackupError(
            "This backup was made by a newer version. Update the app, then try again."
        )
    return archive, manifest


def _check_migrations(applied) -> None:
    loader = MigrationLoader(None, ignore_no_migrations=True)
    known = set(loader.disk_migrations)
    newer = [tuple(m) for m in applied if tuple(m) not in known and m[0] in loader.migrated_apps]
    if newer:
        raise BackupError(
            "This backup was made by a newer version. Update the app, then try again."
        )


def _check_sqlite_file(path: str) -> list:
    with open(path, "rb") as handle:
        if handle.read(len(SQLITE_HEADER)) != SQLITE_HEADER:
            raise BackupError("The database in this backup is damaged.")
    source = sqlite3.connect(path)
    try:
        if source.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise BackupError("The database in this backup is damaged.")
        tables = {row[0] for row in source.execute("SELECT name FROM sqlite_master")}
        if not {"django_migrations", "core_businessprofile"} <= tables:
            raise BackupError("That file isn't a Orvel backup.")
        return [list(row) for row in source.execute("SELECT app, name FROM django_migrations")]
    except sqlite3.DatabaseError:
        raise BackupError("The database in this backup is damaged.") from None
    finally:
        source.close()


def _restore_sqlite(archive, work) -> None:
    incoming = os.path.join(work, SQLITE)
    with archive.open(SQLITE) as source, open(incoming, "wb") as dest:
        shutil.copyfileobj(source, dest)
    _check_migrations(_check_sqlite_file(incoming))
    connections.close_all()
    source = sqlite3.connect(incoming)
    dest = sqlite3.connect(_sqlite_path())
    try:
        source.backup(dest)
    finally:
        dest.close()
        source.close()
    call_command("migrate", interactive=False, verbosity=0)


def _check_same_version(manifest) -> None:
    """A JSON restore needs the database to look exactly as it did."""
    current = {tuple(m) for m in _applied_migrations()}
    if {tuple(m) for m in manifest.get("migrations", [])} != current:
        _check_migrations(manifest.get("migrations", []))
        raise BackupError(
            "This backup was made by a different version of the app. Restore it with the "
            "version that made it (or on a desktop install), then update."
        )


def _restore_json(archive, manifest, work) -> None:
    _check_same_version(manifest)
    data_path = os.path.join(work, DATA)
    with archive.open(DATA) as source, open(data_path, "wb") as dest:
        shutil.copyfileobj(source, dest)
    with transaction.atomic():
        _relax_database_rules("on")
        _empty_backed_up_tables()
        call_command("loaddata", data_path, verbosity=0)
        _relax_database_rules("off")


def _relax_database_rules(state: str) -> None:
    """The database's own rules (dbaudit) would refuse loading an issued
    invoice's lines; they relax while restoring, and only for the tables'
    owner. A local setting: it ends with the transaction at the latest."""
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('orvel.restoring', %s, true)", [state])


def _backed_up(model) -> bool:
    meta = model._meta
    if not meta.managed or meta.proxy:
        return False
    return not any(meta.app_label == rule or meta.label_lower == rule for rule in DUMP_EXCLUDE)


def _empty_backed_up_tables(conn=None) -> None:
    """Delete the rows a backup replaces. Content types, permissions and
    sign-in records stay: migrate made them and the backup refers to them.
    `conn` is another database connection (team mode moving in)."""
    conn = conn or connection
    tables = sorted(
        {
            model._meta.db_table
            for model in apps.get_models(include_auto_created=True)
            if _backed_up(model)
        }
    )
    # Cascade also clears the admin history, which points at users.
    statements = conn.ops.sql_flush(no_style(), tables, allow_cascade=True)
    if conn.vendor == "postgresql":
        # Postgres won't truncate a table with foreign-key checks still pending
        # in this transaction: run them now, and defer them again for the load.
        with conn.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        conn.ops.execute_sql_flush(statements)
        with conn.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL DEFERRED")
        return
    conn.ops.execute_sql_flush(statements)


def media_members(archive):
    """The backup's files as (name, open file) pairs, for core.storage."""
    for member in archive.infolist():
        if member.is_dir() or not member.filename.startswith(MEDIA):
            continue
        with archive.open(member) as source:
            yield member.filename[len(MEDIA) :], source


def _replace_media(archive) -> None:
    """Put the backup's files in place of the current ones (core.storage)."""
    storage.replace_all(media_members(archive))


def restore(fileobj, *, user=None) -> Path:
    """Replace all data with a backup's. Returns the safety copy made first.

    Raises BackupError, with nothing changed, if the file can't be used.
    """
    archive, manifest = _open(fileobj)
    with archive, tempfile.TemporaryDirectory() as work:
        if SQLITE not in archive.namelist() or not is_sqlite():
            if DATA not in archive.namelist():
                raise BackupError("This backup can only be restored in the desktop app.")
            # Check before making the safety copy, so a refused file changes nothing.
            _check_same_version(manifest)
        safety = save_backup(BEFORE_RESTORE_PREFIX)
        if SQLITE in archive.namelist() and is_sqlite():
            _restore_sqlite(archive, work)
        else:
            _restore_json(archive, manifest, work)
        _replace_media(archive)
    audit.record(
        AuditEntry.Action.RESTORE,
        object_type="backup",
        object_label=f"Backup from {manifest.get('created', '?')}",
        changes={"backup": manifest.get("created"), "safety_copy": safety.name},
        user=user,
    )
    return safety


# --- export everything ------------------------------------------------------


EXPORT_APPS = ("core", "contacts")


def _export_models():
    labels = set(EXPORT_APPS)
    for config in apps.get_app_configs():
        if config.name.startswith("modules."):
            labels.add(config.label)
    for model in apps.get_models():
        if model._meta.app_label in labels and not model._meta.abstract:
            yield model


def _plain(value):
    if isinstance(value, FieldFile):
        return value.name or ""
    if isinstance(value, dict | list):
        return json.dumps(value, cls=DjangoJSONEncoder)
    return value


def write_export(fileobj) -> int:
    """Every record as CSV files in a .zip, one file per kind of record.
    Secrets (passwords) are left out. Returns the number of files."""
    count = 0
    with zipfile.ZipFile(fileobj, "w", zipfile.ZIP_DEFLATED) as archive:
        for model in _export_models():
            secret = set(getattr(model, "audit_redact", ()))
            fields = [f for f in model._meta.concrete_fields if f.name not in secret]
            columns = [f.attname for f in fields]
            rows = (
                [_plain(f.value_from_object(obj)) for f in fields]
                for obj in model._base_manager.order_by("pk").iterator()
            )
            archive.writestr(f"{model._meta.label_lower}.csv", "﻿" + csv_text(columns, rows))
            count += 1
        archive.writestr(
            "README.txt",
            "Orvel export. One CSV file per kind of record (UTF-8, opens in Excel).\n"
            "Ids link records: a column ending in _id holds the id of a record in another file.\n"
            "Passwords are not included. To move to another install, use a backup instead.\n",
        )
    return count


def export_bytes() -> bytes:
    buffer = io.BytesIO()
    write_export(buffer)
    return buffer.getvalue()
