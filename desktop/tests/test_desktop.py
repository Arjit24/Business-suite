"""The desktop launcher's helpers. No window or Django server is started here."""

import json
import multiprocessing
import threading
from pathlib import Path
from wsgiref.simple_server import WSGIRequestHandler, make_server

import pytest

from desktop import location, single_instance


@pytest.fixture
def folders(tmp_path, monkeypatch):
    """Point the standard data and config folders into tmp_path."""
    data, config = tmp_path / "data" / "BusinessSuite", tmp_path / "config"
    monkeypatch.setattr(location, "default_dir", lambda: data)
    monkeypatch.setattr(location, "pointer_path", lambda: config / "location.json")
    monkeypatch.delenv(location.DATA_DIR_ENV, raising=False)
    return data, config


# --- where the data lives ---------------------------------------------------


def test_first_start_needs_a_choice(folders):
    assert location.needs_choice()


def test_existing_data_in_standard_folder_skips_the_question(folders):
    data, _ = folders
    data.mkdir(parents=True)
    (data / "db.sqlite3").write_bytes(b"")
    assert not location.needs_choice()


def test_override_skips_the_question(folders, monkeypatch, tmp_path):
    monkeypatch.setenv(location.DATA_DIR_ENV, str(tmp_path / "elsewhere"))
    assert not location.needs_choice()
    assert location.apply() == tmp_path / "elsewhere"


def test_choosing_the_standard_folder(folders, monkeypatch):
    data, config = folders
    assert location.choose(None) == data
    assert json.loads((config / "location.json").read_text()) == {"data_dir": str(data)}
    assert not location.needs_choice()
    monkeypatch.delenv(location.DATA_DIR_ENV, raising=False)
    assert location.apply() == data
    assert location.DATA_DIR_ENV in __import__("os").environ


def test_choosing_another_folder_gets_its_own_subfolder(folders, tmp_path):
    chosen = location.choose(tmp_path / "External")
    assert chosen == tmp_path / "External" / "BusinessSuite"
    assert location.remembered() == chosen


@pytest.mark.parametrize(
    "path", ["Dropbox/Shop", "Library/Mobile Documents/com~apple~CloudDocs", "OneDrive - Acme"]
)
def test_synced_folders_are_refused(folders, tmp_path, path):
    with pytest.raises(ValueError, match="cloud service"):
        location.choose(tmp_path / path)
    assert location.remembered() is None


def test_broken_pointer_counts_as_no_choice(folders):
    _, config = folders
    config.mkdir(parents=True)
    (config / "location.json").write_text("{not json")
    assert location.remembered() is None


# --- one copy per data folder -----------------------------------------------


def _hold_lock(folder, ready, release):
    lock = single_instance.InstanceLock(folder)
    ready.put(lock.acquire())
    release.get()


def test_second_lock_on_same_folder_fails(tmp_path):
    ctx = multiprocessing.get_context("spawn")
    ready, release = ctx.Queue(), ctx.Queue()
    holder = ctx.Process(target=_hold_lock, args=(str(tmp_path), ready, release))
    holder.start()
    try:
        assert ready.get(timeout=20) is True
        assert single_instance.InstanceLock(tmp_path).acquire() is False
        assert single_instance.InstanceLock(tmp_path / "other").acquire() is True
    finally:
        release.put(True)
        holder.join(timeout=20)
    assert single_instance.InstanceLock(tmp_path).acquire() is True  # released on exit


class _Quiet(WSGIRequestHandler):
    def log_message(self, *args):
        pass


def test_focus_endpoint_needs_the_token(tmp_path):
    def app(environ, start_response):
        start_response("200 OK", [("Content-Type", "text/plain")])
        return [b"app"]

    calls = []
    endpoint = single_instance.FocusEndpoint(app, "secret-token")
    endpoint.handler = lambda: calls.append(1)
    server = make_server("127.0.0.1", 0, endpoint, handler_class=_Quiet)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    try:
        single_instance.write_info(tmp_path, port, "wrong-token")
        assert single_instance.ask_running_copy_to_focus(tmp_path, wait_seconds=1) is False
        single_instance.write_info(tmp_path, port, "secret-token")
        assert single_instance.ask_running_copy_to_focus(tmp_path, wait_seconds=5) is True
        assert calls == [1]
    finally:
        server.shutdown()
    single_instance.remove_info(tmp_path)
    assert not Path(tmp_path, single_instance.INFO_NAME).exists()


# --- getting the database ready ---------------------------------------------


@pytest.mark.django_db
def test_prepare_database_refuses_a_database_from_a_newer_version():
    from django.db import connection
    from django.db.migrations.recorder import MigrationRecorder

    from core.schema_guard import DatabaseTooNew
    from desktop import launcher

    launcher.prepare_database()  # up to date: nothing to do
    MigrationRecorder(connection).record_applied("core", "9999_from_the_future")
    with pytest.raises(DatabaseTooNew):
        launcher.prepare_database()


def test_start_up_screen_messages():
    from desktop import launcher

    assert "Starting Orvel…" in launcher.splash_page()
    assert "Your database is being updated…" in launcher.splash_page(
        "Your database is being updated…"
    )
    assert "Install the latest Orvel" in launcher.too_new_body()
    assert launcher.UPDATE_NEEDED == "Update Orvel to keep working"
