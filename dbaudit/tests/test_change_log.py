"""The database's own change log: a trigger on every Orvel table writes
dbaudit_change, which nobody can change or delete."""

import pytest
from django.core import checks
from django.db import IntegrityError, connection, transaction

from contacts import services as contacts
from core.models import AuditEntry
from dbaudit import install
from dbaudit.models import Change

pytestmark = pytest.mark.django_db
postgres_only = pytest.mark.skipif(connection.vendor != "postgresql", reason="Postgres only")


def sql(statement, params=()):
    with connection.cursor() as cursor:
        cursor.execute(statement, params)
        return cursor.rowcount


def test_orvel_tables_cover_this_repos_apps_only():
    tables = install.orvel_tables()
    assert {"core_user", "core_user_groups", "contacts_contact", "orders_document"} <= set(tables)
    assert "core_auditentry" in tables  # matched against the app's log
    assert not {"dbaudit_change", "django_session", "auth_group", "axes_accessattempt"} & set(
        tables
    )
    assert tables["core_user_groups"] == "id"


@pytest.mark.skipif(connection.vendor == "postgresql", reason="SQLite installs")
def test_nothing_on_sqlite():
    assert "dbaudit_change" not in connection.introspection.table_names()
    assert install.missing() == [] and install.install() == []
    assert checks.run_checks(tags=[checks.Tags.database], databases=["default"]) == []


@postgres_only
def test_every_orvel_table_has_the_trigger():
    assert install.missing() == []
    assert checks.run_checks(tags=[checks.Tags.database], databases=["default"]) == []


@postgres_only
def test_a_table_without_the_trigger_is_reported_and_fixed():
    sql("DROP TRIGGER dbaudit_log ON contacts_contact")
    assert install.missing() == ["contacts_contact"]
    errors = checks.run_checks(tags=[checks.Tags.database], databases=["default"])
    assert [e.id for e in errors] == ["dbaudit.E001"]
    assert install.install() == ["contacts_contact"]  # what post_migrate runs
    assert install.missing() == []


@postgres_only
def test_changes_are_logged_with_the_database_login():
    contact = contacts.create_contact(name="Acme Traders")
    contacts.update_contact(contact, name="Acme Ltd", city="Pune")
    sql("UPDATE contacts_contact SET notes = notes WHERE id = %s", [contact.pk])  # no change
    pk = str(contact.pk)
    contacts.delete_contact(contact)

    rows = list(
        Change.objects.filter(table_name="contacts_contact", row_id=pk).order_by("created_at")
    )
    assert [r.action for r in rows] == ["insert", "update", "delete"]
    assert {"name", "city", "updated_at"} <= set(rows[1].changed_columns)
    assert rows[0].changed_columns == []
    with connection.cursor() as cursor:
        cursor.execute("SELECT session_user")
        login = cursor.fetchone()[0]
    assert {r.db_user for r in rows} == {login}
    # The app's own entry is in the same database transaction.
    entry = AuditEntry.objects.filter(object_id=pk, action="create").get()
    logged = Change.objects.get(table_name="core_auditentry", row_id=str(entry.pk))
    assert logged.transaction_id == rows[0].transaction_id


@postgres_only
def test_the_log_is_insert_only():
    contacts.create_contact(name="Acme Traders")
    for statement in (
        "UPDATE dbaudit_change SET db_user = 'someone'",
        "DELETE FROM dbaudit_change",
        "TRUNCATE dbaudit_change",
    ):
        with pytest.raises(IntegrityError, match="can't be changed"), transaction.atomic():
            sql(statement)
    assert Change.objects.exists()
