"""Work that must happen once per business when several installs share one
database: daily jobs and the automatic backup, under a `core.dblock` lock.

Tests marked `postgres` need DATABASE_URL (CI's Postgres run); they use a second
connection to play another computer sharing the database. Tests marked `sqlite`
check single-computer installs keep today's file-based behaviour.
"""

import json

import pytest
from django.db import connection, connections

from core import backup, daily, dblock
from core.models import JobRun

pytestmark = pytest.mark.django_db
postgres = pytest.mark.skipif(
    connection.vendor != "postgresql", reason="needs Postgres (set DATABASE_URL)"
)
sqlite = pytest.mark.skipif(connection.vendor != "sqlite", reason="single-computer install")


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


@sqlite
def test_sqlite_locks_are_always_free():
    assert not dblock.shared()
    with dblock.held("daily") as first, dblock.held("daily") as second:
        assert first and second


@sqlite
def test_sqlite_daily_jobs_keep_their_state_in_the_data_folder(settings):
    assert daily.run() == []
    state = json.loads(settings.SUITE_DAILY_STATE.read_text())
    assert state["done"] == []
    assert daily.last_run() == state["date"]
    assert daily.run() is None
    assert not JobRun.objects.exists()


@sqlite
def test_sqlite_automatic_backup_looks_at_the_backup_folder():
    made = backup.auto_backup()
    assert made and made.name.startswith(backup.AUTO_PREFIX)
    assert backup.auto_backup() is None
    assert not JobRun.objects.exists()


def _try(conn, name) -> bool:
    """Does `conn` get the lock? (Released again at once.)"""
    with dblock.held(name, connection=conn) as got:
        return got


@postgres
def test_only_one_connection_holds_a_lock(other):
    with dblock.held("daily") as got:
        assert got
        assert _try(other, "daily") is False
        assert _try(other, "auto_backup") is True  # a different lock
    assert _try(other, "daily") is True


@postgres
def test_waiting_for_a_lock_gives_up_after_the_timeout(other):
    with dblock.held("daily", connection=other) as got:
        assert got
        with dblock.held("daily", wait=True, timeout=0.2) as mine:
            assert mine is False


@postgres
def test_daily_jobs_run_once_per_business(other):
    with dblock.held("daily", connection=other):
        assert daily.run() is None  # another computer is running them
    assert not JobRun.objects.exists()
    assert daily.run() == []
    assert JobRun.objects.get(name="daily").done == []
    assert daily.run() is None  # already done today, whichever computer asks
    assert daily.run(force=True) == []
    assert _try(other, "daily")  # released


@postgres
def test_automatic_backup_once_per_business(other, settings):
    with dblock.held("auto_backup", connection=other):
        assert backup.auto_backup() is None
    made = backup.auto_backup()
    assert made and JobRun.objects.get(name="auto_backup").done == [made.name]
    made.unlink()  # another computer's folder: the database still says it's done
    assert backup.auto_backup() is None
    assert backup.auto_backup(force=True)
