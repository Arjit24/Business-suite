"""The Owners' page of database changes, with changes the app didn't log flagged."""

import pytest
from django.db import connection
from django.urls import reverse

from contacts import services as contacts
from core.models import User
from core.roles import Role, assign_role
from dbaudit import matching
from dbaudit.models import Change

pytestmark = pytest.mark.django_db
postgres_only = pytest.mark.skipif(connection.vendor != "postgresql", reason="Postgres only")
URL = reverse("db_changes")


def signed_in(client, role):
    user = User.objects.create_user(f"user-{role.name.lower()}")
    assign_role(user, role)
    client.force_login(user)
    return user


@pytest.mark.parametrize("role", [Role.STAFF, Role.MANAGER])
def test_only_owners_see_it(client, role):
    signed_in(client, role)
    assert client.get(URL).status_code == 403


@pytest.mark.skipif(connection.vendor == "postgresql", reason="SQLite installs")
def test_sqlite_install_explains_there_is_none(client):
    signed_in(client, Role.OWNER)
    page = client.get(URL).content.decode()
    assert "Kept in team mode only" in page
    assert "Database changes</a>" not in client.get(reverse("audit_log")).content.decode()


@postgres_only
def test_changes_made_outside_the_app_are_flagged(client):
    signed_in(client, Role.OWNER)
    acme = contacts.create_contact(name="Acme Traders")
    with connection.cursor() as cursor:
        cursor.execute("UPDATE contacts_contact SET name = 'Fake Co' WHERE id = %s", [acme.pk])
        cursor.execute("UPDATE contacts_contact SET updated_at = now() WHERE id = %s", [acme.pk])

    rows = matching.annotate(Change.objects.filter(table_name="contacts_contact"))
    states = {(c.action, tuple(c.changed_columns)): c.app_log for c in rows}
    assert states == {
        ("insert", ()): matching.MATCHED,
        ("update", ("name",)): matching.MISSING,
        ("update", ("updated_at",)): matching.QUIET,
    }
    # Signing in sets last_login, which the app's log leaves out on purpose.
    users = matching.annotate(Change.objects.filter(table_name="core_user"))
    assert {c.app_log for c in users} == {matching.MATCHED, matching.QUIET}
    groups = matching.annotate(Change.objects.filter(table_name="core_user_groups"))
    assert {c.app_log for c in groups} == {matching.UNTRACKED}

    page = client.get(URL).content.decode()
    assert "Not in the audit log" in page and "Logged" in page
    flagged = client.get(URL, {"unlogged": "1"})
    assert [c.changed_columns for c in flagged.context["page"].object_list] == [["name"]]
    listed = {c.table_name for c in client.get(URL).context["page"].object_list}
    assert "core_auditentry" not in listed
    by_table = client.get(URL, {"table": "core_user"}).context["page"].object_list
    assert {c.table_name for c in by_table} == {"core_user"}
    assert "Database changes</a>" in client.get(reverse("audit_log")).content.decode()
