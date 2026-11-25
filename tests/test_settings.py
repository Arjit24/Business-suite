"""Load the desktop and server settings modules with a controlled environment."""

import importlib
import sys

import pytest

from suite.settings.base import BASE_DIR

CLEAN_ENV = {
    "SUITE_SECRET_KEY": None,
    "SUITE_DEBUG": None,
    "DATABASE_URL": None,
    "SUITE_ALLOWED_HOSTS": None,
    "SUITE_SECURE_COOKIES": None,
    "SUITE_SESSION_IDLE_MINUTES": None,
}


@pytest.fixture
def load_settings(monkeypatch, tmp_path):
    """Import suite.settings.<name> fresh, with SUITE_DATA_DIR in a temp folder."""

    def load(name, **env):
        merged = {**CLEAN_ENV, "SUITE_DATA_DIR": str(tmp_path / "data"), **env}
        for key, value in merged.items():
            if value is None:
                monkeypatch.delenv(key, raising=False)
            else:
                monkeypatch.setenv(key, value)
        # Re-import base too, so settings read from the environment there are fresh.
        monkeypatch.delitem(sys.modules, "suite.settings.base", raising=False)
        monkeypatch.delitem(sys.modules, f"suite.settings.{name}", raising=False)
        return importlib.import_module(f"suite.settings.{name}")

    return load


def test_desktop_defaults(load_settings, tmp_path):
    s = load_settings("desktop")
    data = (tmp_path / "data").resolve()
    assert s.DATA_DIR == data
    assert s.DEBUG is False
    assert s.ALLOWED_HOSTS == ["127.0.0.1", "localhost"]
    assert s.DATABASES["default"]["ENGINE"] == "django.db.backends.sqlite3"
    assert s.DATABASES["default"]["NAME"] == data / "db.sqlite3"
    assert (data / "secret_key").read_text() == s.SECRET_KEY


def test_desktop_database_outside_install_folder(load_settings):
    s = load_settings("desktop")
    assert not s.DATABASES["default"]["NAME"].is_relative_to(BASE_DIR)


def test_desktop_debug_opt_in(load_settings):
    assert load_settings("desktop", SUITE_DEBUG="1").DEBUG is True


@pytest.mark.parametrize("name", ["desktop", "server"])
def test_secret_key_env_wins(load_settings, tmp_path, name):
    s = load_settings(name, SUITE_SECRET_KEY="from-env")
    assert s.SECRET_KEY == "from-env"
    assert not (tmp_path / "data" / "secret_key").exists()


@pytest.mark.parametrize("name", ["desktop", "server"])
def test_secret_key_reused_across_starts(load_settings, name):
    first = load_settings(name).SECRET_KEY
    assert load_settings(name).SECRET_KEY == first


def test_server_defaults_to_sqlite_in_data_folder(load_settings, tmp_path):
    s = load_settings("server")
    db = s.DATABASES["default"]
    assert db["ENGINE"] == "django.db.backends.sqlite3"
    assert db["NAME"] == str((tmp_path / "data").resolve() / "db.sqlite3")
    assert s.ALLOWED_HOSTS == []


def test_server_reads_database_url(load_settings):
    s = load_settings(
        "server",
        DATABASE_URL="postgres://u:p@db:5432/suite",
        SUITE_ALLOWED_HOSTS="a.example, b.example",
    )
    db = s.DATABASES["default"]
    assert db["ENGINE"] == "django.db.backends.postgresql"
    assert (db["NAME"], db["USER"], db["HOST"], db["PORT"]) == ("suite", "u", "db", 5432)
    assert s.ALLOWED_HOSTS == ["a.example", "b.example"]


def test_server_secure_defaults(load_settings):
    s = load_settings("server")
    assert s.DEBUG is False
    assert s.SESSION_COOKIE_SECURE is True
    assert s.CSRF_COOKIE_SECURE is True


def test_server_secure_cookies_opt_out(load_settings):
    s = load_settings("server", SUITE_SECURE_COOKIES="0")
    assert s.SESSION_COOKIE_SECURE is False
    assert s.CSRF_COOKIE_SECURE is False


def test_session_idle_timeout_defaults_to_two_hours(load_settings):
    s = load_settings("desktop")
    assert s.SESSION_COOKIE_AGE == 2 * 60 * 60
    assert s.SESSION_SAVE_EVERY_REQUEST is True


def test_session_idle_timeout_configurable(load_settings):
    assert load_settings("server", SUITE_SESSION_IDLE_MINUTES="30").SESSION_COOKIE_AGE == 30 * 60
