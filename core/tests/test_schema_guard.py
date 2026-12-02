"""The version guard (core.schema_guard): a database from a newer version is
refused, and pending migrations run once even when several installs share it.

Tests marked `postgres` need DATABASE_URL (CI's Postgres run); they use a second
connection to play another computer sharing the database.
"""

import json
import zipfile

import pytest
from django.db import connection, connections
from django.db.migrations.recorder import MigrationRecorder

from core import backup, dblock, schema_guard

pytestmark = pytest.mark.django_db
postgres = pytest.mark.skipif(
    connection.vendor != "postgresql", reason="needs Postgres (set DATABASE_URL)"
)


@pytest.fixture(autouse=True)
def folders(settings, tmp_path):
    settings.SUITE_BACKUP_DIR = tmp_path / "backups"
    settings.SUITE_DAILY_STATE = tmp_path / "daily.json"
    settings.MEDIA_ROOT = tmp_path / "media"


@pytest.fixture
def other():
    """A second connection to the same database: another install."""
    conn = connections.create_connection("default")
    yield conn
    conn.close()


def test_an_up_to_date_database_is_left_alone():
    assert schema_guard.unknown_migrations() == []
    assert schema_guard.pending_migrations() == []
    ran = []
    assert schema_guard.prepare(lambda: ran.append(1)) is False
    assert ran == []


def test_a_database_from_a_newer_version_is_refused():
    MigrationRecorder(connection).record_applied("core", "9999_from_the_future")
    assert schema_guard.unknown_migrations() == [("core", "9999_from_the_future")]
    ran = []
    with pytest.raises(schema_guard.DatabaseTooNew, match="Update Orvel to keep working"):
        schema_guard.prepare(lambda: ran.append(1))
    assert ran == []


def test_a_new_app_from_a_newer_version_is_refused_too():
    MigrationRecorder(connection).record_applied("wholesale", "0001_initial")
    with pytest.raises(schema_guard.DatabaseTooNew) as raised:
        schema_guard.refuse_if_too_new()
    assert raised.value.unknown == [("wholesale", "0001_initial")]


def test_migrations_replaced_by_a_squash_still_count_as_known(monkeypatch):
    from django.db.migrations.loader import MigrationLoader

    real = MigrationLoader.build_graph

    def with_squash(self):
        real(self)
        latest = self.disk_migrations[("core", "0009_job_runs")]
        monkeypatch.setattr(latest, "replaces", [("core", "0004_squashed_away")])

    monkeypatch.setattr(MigrationLoader, "build_graph", with_squash)
    MigrationRecorder(connection).record_applied("core", "0004_squashed_away")
    assert schema_guard.unknown_migrations() == []


def test_pending_migrations_run_once(monkeypatch):
    waiting = [["core.9999"]]
    monkeypatch.setattr(schema_guard, "pending_migrations", lambda: waiting[-1])
    ran = []

    def migrate():
        ran.append(1)
        waiting.append([])

    assert schema_guard.prepare(migrate) is True
    assert ran == [1]
    assert schema_guard.prepare(migrate) is False
    assert ran == [1]


def _try(conn, name) -> bool:
    """Does `conn` get the lock? (Released again at once.)"""
    with dblock.held(name, connection=conn) as got:
        return got


@postgres
def test_another_install_updating_the_database_is_waited_for(other, monkeypatch):
    waiting = [["core.9999"]]
    monkeypatch.setattr(schema_guard, "pending_migrations", lambda: waiting[-1])
    told, ran = [], []
    hold = dblock.held(schema_guard.LOCK, connection=other)
    assert hold.__enter__()

    def on_wait(message):
        told.append(message)
        waiting.append([])  # the other install finishes…
        hold.__exit__(None, None, None)  # …and lets go

    assert schema_guard.prepare(lambda: ran.append(1), on_wait=on_wait, wait_seconds=5) is False
    assert told == [schema_guard.UPDATING]
    assert ran == []


@postgres
def test_the_install_that_updates_holds_the_lock_meanwhile(other, monkeypatch):
    waiting = [["core.9999"]]
    monkeypatch.setattr(schema_guard, "pending_migrations", lambda: waiting[-1])
    seen = []

    def migrate():
        seen.append(_try(other, schema_guard.LOCK))
        waiting.append([])

    assert schema_guard.prepare(migrate) is True
    assert seen == [False]
    assert _try(other, schema_guard.LOCK)


@postgres
def test_postgres_copy_before_an_update(settings):
    from core.models import BusinessProfile

    BusinessProfile.get()
    path = backup.snapshot_before_update()
    with zipfile.ZipFile(path) as archive:
        manifest = json.loads(archive.read(backup.MANIFEST))
        profile = json.loads(archive.read(f"{backup.TABLES}core_businessprofile.json"))
        assert f"{backup.TABLES}django_migrations.json" in archive.namelist()
    assert manifest["database"] == "postgresql"
    assert ["core", "0009_job_runs"] in manifest["migrations"]
    assert "id" in profile["columns"] and len(profile["rows"]) == 1
    with open(path, "rb") as handle, pytest.raises(backup.BackupError, match="can't be restored"):
        backup.restore(handle)
