"""Email and cloud-backup settings shared by a team (Phase 7 step 8):
core.shared_settings, the emails waiting for an Owner's computer
(core.mailer), and, on Postgres, who the database lets read them."""

import base64
import json
import os
import zipfile
from unittest import mock

import pytest
from django.core import mail
from django.db import ProgrammingError, connection, transaction

from core import audit, backup, cloud_backup, mailer, shared_settings
from core.models import AuditEntry, OutgoingEmail, SharedSetting, User
from core.roles import Role, assign_role
from core.testing import as_database_login

pytestmark = pytest.mark.django_db

EMAIL = {
    "host": "smtp.example.com",
    "port": "587",
    "security": "starttls",
    "username": "accounts",
    "password": "app-password",
    "from_email": "accounts@asha.example",
    "from_name": "Asha Tea House",
    "overdue_days": 7,
    "followups": True,
}
CLOUD = {
    "kind": "s3",
    "keep": 30,
    "bucket": "asha-backups",
    "endpoint": "https://s3.example.com",
    "access_key": "AKIA-asha",
    "secret_key": "storage-secret",
    "salt": "c2FsdA==",
    "key": "ZGVyaXZlZC1rZXk=",
    "last": {"ok": True, "at": "2026-12-01T10:00:00+00:00", "name": "x.suitebak"},
}
SECRETS = ("app-password", "storage-secret", "ZGVyaXZlZC1rZXk=")


@pytest.fixture(autouse=True)
def files(settings, tmp_path):
    settings.SUITE_EMAIL_CONFIG = tmp_path / "email.json"
    settings.SUITE_CLOUD_BACKUP_CONFIG = tmp_path / "cloud-backup.json"
    settings.SUITE_BACKUP_DIR = tmp_path / "backups"


@pytest.fixture
def team_store():
    """As in team mode: the settings live in the database."""
    with mock.patch.object(shared_settings, "in_database", return_value=True):
        yield


def person(username, role, email=""):
    user = User.objects.create_user(username, password="x", email=email)
    assign_role(user, role)
    return User.objects.get(pk=user.pk)


def everything_logged() -> str:
    return json.dumps(list(AuditEntry.objects.values_list("changes", flat=True)))


# --- one place to ask ----------------------------------------------------------------


def test_single_computer_installs_keep_their_files():
    mailer.save(EMAIL)
    cloud_backup.save(CLOUD)
    assert json.loads(mailer.config_path().read_text()) == EMAIL
    assert oct(cloud_backup.config_path().stat().st_mode & 0o777) == "0o600"
    assert mailer.load() == EMAIL and cloud_backup.load() == CLOUD
    assert not SharedSetting.objects.exists()
    assert shared_settings.can_read_secrets()
    cloud_backup.turn_off()
    assert not cloud_backup.config_path().exists()


def test_in_team_mode_they_live_in_the_database(team_store):
    mailer.save(EMAIL)
    cloud_backup.save(CLOUD)
    assert not mailer.config_path().exists() and not cloud_backup.config_path().exists()
    row = SharedSetting.objects.get(name="email")
    assert row.secret == {"password": "app-password"}
    assert "password" not in row.value and row.value["host"] == "smtp.example.com"
    cloud = SharedSetting.objects.get(name="cloud_backup")
    assert cloud.secret == {"secret_key": "storage-secret", "key": "ZGVyaXZlZC1rZXk="}
    assert cloud.status == {"last": CLOUD["last"]} and "last" not in cloud.value
    assert mailer.load() == EMAIL and cloud_backup.load() == CLOUD
    assert mailer.is_set_up() and cloud_backup.is_set_up()

    # Noting the last backup changes only the status.
    before = cloud.value
    cloud_backup.note_failure(OSError("no network"))
    cloud.refresh_from_db()
    assert cloud.status["last"]["ok"] is False and cloud.value == before
    assert cloud.secret["secret_key"] == "storage-secret"

    cloud_backup.turn_off()
    assert not SharedSetting.objects.filter(name="cloud_backup").exists()
    assert not cloud_backup.is_set_up()


def test_secrets_stay_out_of_the_audit_log(team_store):
    mailer.save(EMAIL)
    mailer.save(EMAIL | {"password": "new-password", "from_name": "Asha"})
    cloud_backup.save(CLOUD)
    cloud_backup.turn_off()
    entries = AuditEntry.objects.filter(object_type="core.sharedsetting")
    assert entries.count() == 4  # two saves, a create and a delete
    logged = everything_logged()
    for secret in (*SECRETS, "new-password"):
        assert secret not in logged
    changed = entries.filter(action=AuditEntry.Action.UPDATE).first().changes
    assert changed["secret"] == [audit.REDACTED, audit.REDACTED]
    assert "status" not in json.dumps([e.changes for e in entries])


def test_never_in_backups_and_a_restore_keeps_them(team_store):
    mailer.save(EMAIL)
    cloud_backup.save(CLOUD)
    path = backup.save_backup("test-")
    with zipfile.ZipFile(path) as archive:
        everything = b"".join(archive.read(name) for name in archive.namelist())
    for secret in SECRETS:
        assert secret.encode() not in everything
    assert b'"model": "core.sharedsetting"' not in everything
    with open(path, "rb") as handle:
        backup.restore(handle)
    assert mailer.load() == EMAIL and cloud_backup.load()["secret_key"] == "storage-secret"


def test_moving_in_copies_the_files(tmp_path):
    mailer.save(EMAIL)
    cloud_backup.save(CLOUD)
    assert sorted(shared_settings.copy_files_into("default")) == ["cloud_backup", "email"]
    with mock.patch.object(shared_settings, "in_database", return_value=True):
        assert mailer.load() == EMAIL and cloud_backup.load() == CLOUD
    assert mailer.config_path().exists()  # used again if this computer leaves


def test_nothing_to_copy_without_files():
    assert shared_settings.copy_files_into("default") == []
    assert not SharedSetting.objects.exists()


# --- emails waiting for an Owner's computer ---------------------------------------------------


@pytest.fixture
def not_here(team_store):
    with mock.patch.object(mailer, "sends_here", return_value=False):
        yield


def test_without_the_password_an_email_waits(not_here):
    mailer.save(EMAIL)
    staff = person("sam", Role.STAFF)
    sent = mailer.send(
        to=["c@customer.example"],
        subject="Invoice INV-1",
        body="Hello",
        attachments=[("INV-1.pdf", b"%PDF-1", "application/pdf")],
        about=staff,
        user=staff,
    )
    assert sent is False and mail.outbox == []
    waiting = OutgoingEmail.objects.get()
    assert waiting.to == ["c@customer.example"] and waiting.asked_by_id == staff.pk
    assert waiting.asked_by_label == "sam" and waiting.about_id == str(staff.pk)
    assert base64.b64decode(waiting.attachments[0][1]) == b"%PDF-1"
    entry = AuditEntry.objects.get(object_id=str(staff.pk), changes__has_key="email_waiting")
    assert entry.changes["subject"] == "Invoice INV-1"


def test_an_owners_computer_sends_what_waits(not_here):
    mailer.save(EMAIL)
    staff = person("sam", Role.STAFF)
    mailer.send(to=["c@customer.example"], subject="Hi", body="x", user=staff)
    mailer.send(
        to=["d@customer.example"],
        subject="With a file",
        body="y",
        attachments=[("a.pdf", b"%PDF", "application/pdf")],
        user=staff,
    )
    with mock.patch.object(mailer, "sends_here", return_value=True):
        done = mailer.send_waiting()
    assert len(done) == 2 and not OutgoingEmail.objects.exists()
    assert [m.to for m in mail.outbox] == [["c@customer.example"], ["d@customer.example"]]
    assert mail.outbox[1].attachments[0][1] == b"%PDF"
    assert mail.outbox[0].from_email == "Asha Tea House <accounts@asha.example>"
    sent = AuditEntry.objects.filter(changes__has_key="emailed_to")
    assert sent.count() == 2 and sent.first().changes["asked_by"] == "sam"


def test_failures_are_tried_again_then_kept(not_here):
    mailer.save(EMAIL)
    mailer.send(to=["c@customer.example"], subject="Hi", body="x")
    with (
        mock.patch.object(mailer, "sends_here", return_value=True),
        mock.patch.object(mailer, "_deliver", side_effect=mailer.MailError("refused")),
    ):
        for _ in range(mailer.MAX_TRIES + 2):
            mailer.send_waiting()
    item = OutgoingEmail.objects.get()
    assert item.tries == mailer.MAX_TRIES and item.error == "refused"
    mailer.try_again(item.pk)
    with mock.patch.object(mailer, "sends_here", return_value=True):
        assert mailer.send_waiting() == ["Sent 'Hi' to c@customer.example"]
    mailer.send(to=["c@customer.example"], subject="Bye", body="x")
    mailer.discard(OutgoingEmail.objects.get().pk)
    assert not OutgoingEmail.objects.exists() and len(mail.outbox) == 1


def test_nothing_waits_outside_team_mode():
    mailer.save(EMAIL)
    assert mailer.send(to=["c@customer.example"], subject="Hi", body="x") is True
    assert len(mail.outbox) == 1 and mailer.send_waiting() == []


def test_the_email_page_lists_what_waits(client, not_here):
    mailer.save(EMAIL)
    mailer.send(to=["c@customer.example"], subject="Invoice INV-9", body="x")
    client.force_login(person("asha", Role.OWNER))
    with mock.patch("core.views.team", mock.Mock(is_on=mock.Mock(return_value=True))):
        page = client.get("/settings/email/")
        assert b"Invoice INV-9" in page.content and b"only Owners can read" in page.content
        item = OutgoingEmail.objects.get()
        with mock.patch.object(mailer, "sends_here", return_value=True):
            client.post("/settings/email/", {"action": "send_waiting"})
    assert not OutgoingEmail.objects.filter(pk=item.pk).exists() and len(mail.outbox) == 1


# --- on Postgres: what each login may read and write -------------------------------------------

needs_postgres = pytest.mark.skipif(
    not (os.environ.get("DATABASE_URL") or "").startswith(("postgres://", "postgresql://")),
    reason="needs DATABASE_URL for Postgres",
)


def allowed(statement, params=None) -> bool:
    """Does the database let the current login run this? (Undone either way.)"""
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(statement, params)
            transaction.set_rollback(True)
    except ProgrammingError as error:
        if "permission denied" in str(error) or "row-level security" in str(error):
            return False
        raise
    return True


def rows(statement, params=None):
    with connection.cursor() as cursor:
        cursor.execute(statement, params)
        return cursor.fetchall()


@pytest.fixture
def team(team_store):
    from core.modules import enable

    enable("contacts")
    enable("orders")
    mailer.save(EMAIL)
    cloud_backup.save(CLOUD)
    return {
        "owner": person("asha", Role.OWNER),
        "manager": person("kiran", Role.MANAGER),
        "staff": person("sam", Role.STAFF),
    }


NEW_SETTING = (
    "INSERT INTO core_sharedsetting (id, created_at, updated_at, name, value, secret, status) "
    "VALUES (gen_random_uuid(), now(), now(), 'other', '{}', '{}', '{}')"
)


@needs_postgres
def test_only_owners_read_the_secrets(team):
    for name, user in team.items():
        owner = name == "owner"
        with as_database_login(user):
            assert shared_settings.can_read_secrets() is owner
            assert allowed("SELECT secret FROM core_sharedsetting") is owner
            # The email row's plain settings are everyone's; the cloud row the Owners'.
            names = sorted(r[0] for r in rows("SELECT name FROM core_sharedsetting"))
            assert names == (["cloud_backup", "email"] if owner else ["email"]), name
            assert mailer.load() == (
                EMAIL if owner else {k: v for k, v in EMAIL.items() if k != "password"}
            )
            assert cloud_backup.load() == (CLOUD if owner else {})
            assert mailer.sends_here() is owner
            assert allowed("UPDATE core_sharedsetting SET value = '{}'") is owner
            assert allowed(NEW_SETTING) is owner


@needs_postgres
def test_owners_save_the_settings_as_themselves(team):
    with as_database_login(team["owner"]):
        mailer.save(EMAIL | {"password": "changed-pw-9"})
        cloud_backup.note_failure(OSError("offline"))
    with (
        as_database_login(team["manager"]),
        pytest.raises(ProgrammingError),
        transaction.atomic(),
    ):
        mailer.save(EMAIL)
    assert mailer.load()["password"] == "changed-pw-9"
    assert cloud_backup.load()["last"]["ok"] is False
    # The database's own change log names the columns, never their values.
    logged = rows(
        "SELECT action, changed_columns::text, row_to_json(c)::text FROM dbaudit_change c "
        "WHERE table_name = 'core_sharedsetting'"
    )
    assert ("update", '["secret", "updated_at"]') in [(a, c) for a, c, _ in logged]
    for secret in (*SECRETS, "changed-pw-9"):
        assert all(secret not in text for _, _, text in logged)


@needs_postgres
def test_who_may_leave_an_email_waiting(team):
    insert = (
        'INSERT INTO core_outgoingemail (id, created_at, updated_at, "to", subject, body, '
        "attachments, about_type, about_id, about_label, asked_by_id, asked_by_label, tries, "
        "error) VALUES (gen_random_uuid(), now(), now(), '[]', 's', 'b', '[]', '', '', '', "
        "%s, '', 0, '')"
    )
    staff, manager = team["staff"], team["manager"]
    with as_database_login(manager):
        assert allowed(insert, [str(manager.pk)])
        assert not allowed(insert, [str(staff.pk)])  # never in someone else's name
        assert not allowed("SELECT subject FROM core_outgoingemail")
        with connection.cursor() as cursor:
            cursor.execute(insert, [str(manager.pk)])
    with as_database_login(staff):  # Staff can't email documents (orders.manage_orders)
        assert not allowed(insert, [str(staff.pk)])
    with as_database_login(team["owner"]):
        assert rows("SELECT count(*) FROM core_outgoingemail") == [(1,)]
        assert allowed("DELETE FROM core_outgoingemail")


@needs_postgres
def test_a_managers_email_waits_for_an_owner(team):
    manager = team["manager"]
    with as_database_login(manager):
        assert (
            mailer.send(to=["c@customer.example"], subject="Reminder", body="x", user=manager)
            is False
        )
        assert mailer.send_waiting() == []  # can't read the password: not this computer's job
    assert mail.outbox == []
    with as_database_login(team["owner"]):
        assert mailer.send_waiting() == ["Sent 'Reminder' to c@customer.example"]
    assert len(mail.outbox) == 1 and not OutgoingEmail.objects.exists()
