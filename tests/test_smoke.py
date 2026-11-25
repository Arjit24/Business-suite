import importlib

import pytest
from django.core.management import call_command
from django.db import connection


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
    assert "core_user" in tables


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
    # Admin pages send people to the admin's own sign-in page.
    assert response["Location"] == "/admin/login/?next=/admin/"
