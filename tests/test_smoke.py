import importlib
import sys

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.db import connection


def load_settings(name, monkeypatch, env):
    """Import suite.settings.<name> fresh, with the given environment variables."""
    for key, value in env.items():
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    monkeypatch.delitem(sys.modules, f"suite.settings.{name}", raising=False)
    return importlib.import_module(f"suite.settings.{name}")


def test_desktop_settings_load(monkeypatch):
    s = load_settings("desktop", monkeypatch, {"SUITE_SECRET_KEY": "k", "SUITE_DEBUG": None})
    assert s.SECRET_KEY == "k"
    assert s.DEBUG is False
    assert s.ALLOWED_HOSTS == ["127.0.0.1", "localhost"]
    assert s.DATABASES["default"]["ENGINE"] == "django.db.backends.sqlite3"


def test_desktop_debug_opt_in(monkeypatch):
    s = load_settings("desktop", monkeypatch, {"SUITE_SECRET_KEY": "k", "SUITE_DEBUG": "1"})
    assert s.DEBUG is True


@pytest.mark.parametrize("name", ["desktop", "server"])
def test_missing_secret_key_fails(monkeypatch, name):
    env = {"SUITE_SECRET_KEY": None, "DATABASE_URL": "sqlite:///x.sqlite3"}
    with pytest.raises(ImproperlyConfigured):
        load_settings(name, monkeypatch, env)


def test_server_requires_database_url(monkeypatch):
    with pytest.raises(ImproperlyConfigured):
        load_settings("server", monkeypatch, {"SUITE_SECRET_KEY": "k", "DATABASE_URL": None})


def test_server_settings_load(monkeypatch):
    env = {
        "SUITE_SECRET_KEY": "k",
        "DATABASE_URL": "postgres://u:p@db:5432/suite",
        "SUITE_ALLOWED_HOSTS": "a.example, b.example",
        "SUITE_SECURE_COOKIES": None,
        "SUITE_DEBUG": None,
    }
    s = load_settings("server", monkeypatch, env)
    assert s.DATABASES["default"]["ENGINE"] == "django.db.backends.postgresql"
    assert s.DATABASES["default"]["NAME"] == "suite"
    assert s.ALLOWED_HOSTS == ["a.example", "b.example"]
    assert s.SESSION_COOKIE_SECURE is True
    assert s.CSRF_COOKIE_SECURE is True
    assert s.DEBUG is False


def test_settings_test_module_loads():
    s = importlib.import_module("suite.settings.test")
    assert s.DEBUG is False


def test_system_check_passes():
    call_command("check", "--fail-level", "WARNING")


@pytest.mark.django_db
def test_no_missing_migrations():
    call_command("makemigrations", "--check", "--dry-run", verbosity=0)


@pytest.mark.django_db
def test_migrations_applied():
    tables = connection.introspection.table_names()
    assert "django_migrations" in tables
    assert "auth_user" in tables


def test_healthz(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.content == b"ok"
    assert response["Content-Type"].startswith("text/plain")
    assert client.head("/healthz").status_code == 200
    assert client.post("/healthz").status_code == 405


@pytest.mark.django_db
def test_admin_requires_login(client):
    response = client.get("/admin/")
    assert response.status_code == 302
    assert "/admin/login/" in response["Location"]
