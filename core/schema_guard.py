"""Keep the app and its database at the same version when several installs share it.

At start (desktop/launcher.py), before anything reads the database:

- The database has migrations this app doesn't know → another computer runs a
  newer Orvel and has updated the database. Refuse to open (`DatabaseTooNew`):
  older code writing into newer tables can damage them.
- This app has migrations the database lacks → bring the database up to date,
  once: take the "migrate" lock, check again (another install may have just
  done it), save a copy (`backup.snapshot_before_update`), migrate, release.
  Installs that start meanwhile wait, calling `on_wait` so they can show
  "Your database is being updated", and look again when the lock is free.

On SQLite the database belongs to this install alone, so the lock does
nothing, but a database from a newer version is still refused.
"""

import logging
from collections.abc import Callable

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.recorder import MigrationRecorder

from core import dblock

log = logging.getLogger(__name__)

LOCK = "migrate"
UPDATING = "Your database is being updated"
WAIT_SECONDS = 2.0  # between looks while another install updates the database


class DatabaseTooNew(Exception):
    """The database was updated by a newer version of the app."""

    def __init__(self, unknown):
        self.unknown = sorted(unknown)
        super().__init__(
            "Update Orvel to keep working. Your database was updated by a newer version "
            "on another computer; this version can't use it safely."
        )


def unknown_migrations(conn=None) -> list[tuple[str, str]]:
    """Migrations recorded in the database that this app's code doesn't have.

    Migrations a squashed migration replaced count as known, even when their
    files are gone.
    """
    conn = conn or connection
    recorder = MigrationRecorder(conn)
    if not recorder.has_table():
        return []
    loader = MigrationLoader(None, ignore_no_migrations=True)
    known = set(loader.disk_migrations)
    for migration in loader.disk_migrations.values():
        known.update(migration.replaces)
    return sorted(set(recorder.applied_migrations()) - known)


def pending_migrations(conn=None) -> list:
    """Migrations this app has that the database hasn't applied yet."""
    executor = MigrationExecutor(conn or connection)
    return executor.migration_plan(executor.loader.graph.leaf_nodes())


def refuse_if_too_new(conn=None) -> None:
    unknown = unknown_migrations(conn)
    if unknown:
        raise DatabaseTooNew(unknown)


def prepare(
    migrate: Callable[[], None],
    *,
    on_wait: Callable[[str], None] | None = None,
    wait_seconds: float = WAIT_SECONDS,
) -> bool:
    """Make the database ready for this version of the app.

    `migrate()` saves a copy and applies the migrations; it runs at most once,
    under the lock. Returns True if this install updated the database.
    Raises DatabaseTooNew if the database is ahead of the app.
    """
    told = False
    while True:
        refuse_if_too_new()
        if not pending_migrations():
            return False
        with dblock.held(LOCK, wait=False) as got:
            if got:
                # Look again under the lock: whoever held it may have just finished.
                refuse_if_too_new()
                if not pending_migrations():
                    return False
                migrate()
                return True
        if not told:
            log.info("Another install is updating the database; waiting.")
            told = True
        if on_wait:
            on_wait(UPDATING)
        with dblock.held(LOCK, wait=True, timeout=wait_seconds):
            pass  # wait until the other install is done (or a little while)
