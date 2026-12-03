"""Team mode sign-in (Phase 7 step 6): each person's own database login.

The first tests need no database server. The rest run on Postgres (when
DATABASE_URL points at one): the test database gets the gate and member
logins, and people sign in as their own login, as in team mode.
"""

import os
from unittest import mock

import psycopg
import pytest
from axes.handlers.proxy import AxesProxyHandler
from django.contrib.auth.signals import user_login_failed
from django.core.exceptions import ValidationError
from django.db import connection, connections
from django.test import RequestFactory, override_settings

from core import accounts, team, team_admin, team_auth, team_login, team_roles
from core.models import BusinessProfile, User
from core.passwords import TeamModeLengthValidator
from core.roles import Role, assign_role

PASSWORD = "correct-horse-battery-staple"
TEAM = {"host": "ep-x.neon.tech", "name": "neondb", "gate_role": "neondb_gate", "business": "B"}
KDF = {"time_cost": 1, "memory_cost": 256, "parallelism": 1}


# --- without a database server ----------------------------------------------------


def test_derived_passwords():
    salt = team_login.new_salt()
    secret = team_login.derive(PASSWORD, salt, **KDF)
    assert secret == team_login.derive(PASSWORD, salt, **KDF)
    assert len(secret) == 43 and PASSWORD not in secret
    assert secret != team_login.derive(PASSWORD, team_login.new_salt(), **KDF)
    assert secret != team_login.derive(PASSWORD + "!", salt, **KDF)


def test_logins_live_in_memory_only():
    login = team_login.Login(role_name="r", secret="s3cret", user_id="u1")
    assert "s3cret" not in repr(login)
    token = team_login.hold(login)
    assert team_login.find(token) is login
    team_login.forget_user("u1")
    assert team_login.find(token) is None
    token = team_login.hold(login)
    team_login.forget(token)
    assert team_login.find(token) is None
    with override_settings(SESSION_COOKIE_AGE=0):
        token = team_login.hold(login)
        assert team_login.find(token) is None  # idle too long


def test_credentials_follow_the_context():
    login = team_login.Login(role_name="asha_role", secret="x")
    assert team_login.credentials() is None
    reset = team_login.activate(login)
    assert team_login.credentials() == ("asha_role", "x")
    with team_login.acting_as("admin", "y"):
        assert team_login.credentials() == ("admin", "y")
    team_login.deactivate(reset)
    assert team_login.credentials() is None


def test_admin_copy_is_locked_by_a_password(tmp_path):
    target = team.Target("h", 5432, "db", "owner", "admin-pw", {"channel_binding": "require"})
    with override_settings(SUITE_TEAM_DIR=tmp_path):
        team_admin.wrap(target, PASSWORD, username="Asha")
        team_admin.wrap(target, "KEY-1", username="asha", kind=team_admin.RECOVERY)
        text = (tmp_path / team_admin.FILE_NAME).read_text()
        assert "admin-pw" not in text and "owner" not in text
        assert oct((tmp_path / team_admin.FILE_NAME).stat().st_mode & 0o777) == "0o600"
        assert team_admin.unwrap(PASSWORD, username="ASHA") == target
        assert team_admin.unwrap("wrong", username="asha") is None
        assert team_admin.unwrap(PASSWORD, username="sam") is None
        assert team_admin.unwrap("KEY-1", username="asha", kind=team_admin.RECOVERY) == target
        assert team_admin.unwrap("KEY-1", username="asha") is None  # not the password copy
        team_admin.remove("asha", team_admin.PASSWORD)
        assert not team_admin.has_wrap("asha") and team_admin.has_wrap("asha", "recovery")
        team_admin.remove("asha")
        assert not (tmp_path / team_admin.FILE_NAME).exists()


def test_team_mode_needs_long_passwords(db):
    validator = TeamModeLengthValidator()
    validator.validate("short-pass")  # not in team mode
    with override_settings(SUITE_TEAM=TEAM):
        with pytest.raises(ValidationError, match="at least 12"):
            validator.validate("short-pass")
        validator.validate("a-longer-passphrase")
        assert "12" in validator.get_help_text()


@pytest.fixture
def owner(db):
    user = User.objects.create_user("asha", password=PASSWORD)
    assign_role(user, Role.OWNER)
    profile = BusinessProfile.get()
    profile.name = "Asha Tea House"
    profile.save()
    return user


def test_without_the_admin_login_owners_get_a_clear_message(owner):
    sam = User.objects.create_user("sam", password="x")
    with override_settings(SUITE_TEAM=TEAM):
        assert not accounts.email_ready()
        with pytest.raises(accounts.AccountError) as error:
            accounts.add_user(username="kim", role=Role.STAFF)
        assert str(error.value) == accounts.NEEDS_ADMIN
        with pytest.raises(accounts.AccountError, match="admin login"):
            accounts.reset_to_temporary(sam, by=owner)
        with pytest.raises(accounts.AccountError, match="admin login"):
            accounts.update_user(
                sam,
                role=Role.STAFF,
                is_active=False,
                first_name="",
                last_name="",
                email="",
                by=owner,
            )
    assert not User.objects.filter(username="kim").exists()
    assert User.objects.get(username="sam").is_active


def test_a_session_whose_login_is_gone_is_signed_out(client, owner):
    client.force_login(owner)
    with override_settings(SUITE_TEAM=TEAM):
        response = client.get("/")
    assert response.status_code == 302 and "/accounts/login/" in response["Location"]


def test_sign_in_page_needs_no_database(client, db):
    with (
        override_settings(SUITE_TEAM=TEAM),
        mock.patch.object(connection, "cursor", side_effect=AssertionError("no queries")),
    ):
        page = client.get("/accounts/login/")
    assert page.status_code == 200 and "B" in page.content.decode()


def test_a_database_that_needs_updating_waits_for_the_owner():
    login = team_login.Login(role_name="r", secret="s")
    with (
        mock.patch("core.schema_guard.refuse_if_too_new"),
        mock.patch("core.schema_guard.pending_migrations", return_value=["0011"]),
        mock.patch.object(team_auth, "update_database") as update,
    ):
        assert team_auth.check_database(login) == team_auth.NEEDS_UPDATE
        login.admin = object()
        assert team_auth.check_database(login) is None
    update.assert_called_once_with(login.admin)


def test_background_work_runs_as_someone_signed_in():
    with team_auth.background(int(Role.OWNER)) as can:
        assert can  # not in team mode
    with override_settings(SUITE_TEAM=TEAM):
        with team_auth.background(int(Role.OWNER)) as can:
            assert not can
        staff = team_login.Login(role_name="staff", secret="1", user_id="a", rank=int(Role.STAFF))
        boss = team_login.Login(role_name="boss", secret="2", user_id="b", rank=int(Role.OWNER))
        tokens = [team_login.hold(staff), team_login.hold(boss)]
        with team_auth.background(int(Role.MANAGER)) as can:
            assert can and team_login.credentials() == ("boss", "2")
        for token in tokens:
            team_login.forget(token)


# --- on Postgres ------------------------------------------------------------------------

needs_postgres = pytest.mark.skipif(
    not (os.environ.get("DATABASE_URL") or "").startswith(("postgres://", "postgresql://")),
    reason="needs DATABASE_URL for Postgres",
)


@pytest.fixture
def team_on(tmp_path, transactional_db):
    """The test database as a team database: gate and member logins, team
    settings, and the admin connection (the test server's own login)."""
    from django.contrib.auth.models import Group, Permission

    from core.modules import app_label_for, manifests, sync_permissions

    for role in Role:  # an earlier transactional test emptied the tables
        Group.objects.get_or_create(name=role.group_name)
    sync_permissions()
    # Flushing kept the permissions but not the groups: give them back.
    for manifest in manifests():
        label = app_label_for(manifest.key)
        for codename, _, default_role in manifest.permissions:
            perm = Permission.objects.get(content_type__app_label=label, codename=codename)
            for role in Role:
                if role >= default_role:
                    Group.objects.get(name=role.group_name).permissions.add(perm)
    db = connection.settings_dict
    admin = team.Target(
        db["HOST"] or "localhost", int(db["PORT"] or 5432), db["NAME"], db["USER"], db["PASSWORD"]
    )
    gate, gate_password = team_roles.install(admin)
    config = {
        "host": admin.host,
        "port": admin.port,
        "name": admin.name,
        "gate_role": gate,
        "gate_password": gate_password,
        "business": "Asha Tea House",
    }
    with override_settings(
        SUITE_TEAM=config, SUITE_TEAM_DIR=tmp_path, **team.other_settings(tmp_path)
    ):
        AxesProxyHandler.get_implementation(force=True)
        yield admin
    AxesProxyHandler.get_implementation(force=True)
    team_login.forget_all()
    connections.close_all()
    with team._connect(admin) as conn:
        conn.execute("DELETE FROM orvel_gate.login")
        conn.execute("DELETE FROM orvel_gate.setting")
        prefix = team_roles.gate_role(admin.name).removesuffix("gate")
        roles = [
            r[0]
            for r in conn.execute(
                "SELECT rolname FROM pg_roles WHERE starts_with(rolname, %s) ORDER BY rolname DESC",
                [prefix],
            )
        ]
        for role in roles:  # people's logins first ("_u_…" sorts after "_member")
            conn.execute(f'DROP OWNED BY "{role}"')
            conn.execute(f'DROP ROLE "{role}"')


@pytest.fixture
def team_owner(team_on):
    user = User.objects.create_user("asha", password=PASSWORD)
    assign_role(user, Role.OWNER)
    profile = BusinessProfile.get()
    profile.name = "Asha Tea House"
    profile.save()
    team_roles.put_login(team_on, username="asha", user_pk=user.pk, password=PASSWORD)
    team_admin.wrap(team_on, PASSWORD, username="asha")
    return user


def sign_in(client, username, password):
    return client.post("/accounts/login/", {"username": username, "password": password})


def login_of(client) -> team_login.Login | None:
    return team_login.find(client.session.get(team_login.SESSION_KEY))


def connect(admin, user, password):
    return psycopg.connect(
        host=admin.host,
        port=admin.port,
        dbname=admin.name,
        user=user,
        password=password,
        autocommit=True,
    )


def own_secret(username, password):
    info = team_login.login_info(username)
    return info.role_name, team_login.derive(password, info.salt, **info.params)


@needs_postgres
def test_sign_in_as_your_own_login(client, team_owner, team_on, tmp_path):
    response = sign_in(client, "Asha", PASSWORD)
    assert response.status_code == 302, response.content.decode()[:500]
    login = login_of(client)
    assert login.role_name == team_roles.person_role(team_on.name, team_owner.pk)
    assert login.user_id == str(team_owner.pk) and login.rank == Role.OWNER
    assert login.admin == team_on  # unlocked by the Owner's password

    assert client.get("/").status_code == 200
    assert connection.connected_as == login.role_name  # the page ran as Asha's login
    with connection.cursor() as cursor:
        cursor.execute("SELECT session_user, count(*) FROM django_session GROUP BY 1")
        rows = cursor.fetchall()
    assert rows == []  # sessions are files on this computer
    assert any((tmp_path / team.SESSIONS_DIR).iterdir())

    team_login.forget_all()  # the app restarted
    response = client.get("/")
    assert response.status_code == 302 and "/accounts/login/" in response["Location"]


@needs_postgres
def test_wrong_passwords_are_refused_and_counted(client, team_owner):
    failed = []

    def count(sender, **kwargs):
        failed.append(kwargs["credentials"]["username"])

    user_login_failed.connect(count)
    try:
        assert sign_in(client, "asha", "not-the-password").status_code == 200
        assert sign_in(client, "nobody", PASSWORD).status_code == 200
    finally:
        user_login_failed.disconnect(count)
    assert failed == ["asha", "nobody"]
    assert login_of(client) is None


@needs_postgres
def test_gate_reads_no_tables(team_owner, team_on):
    from django.conf import settings

    gate = settings.SUITE_TEAM
    with connect(team_on, gate["gate_role"], gate["gate_password"]) as conn:
        assert conn.execute("SELECT role_name FROM orvel_gate.login_info('ASHA')").fetchone()
        for table in ("core_user", "orvel_gate.login", "orvel_gate.setting"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(f"SELECT * FROM {table}")  # noqa: S608


@needs_postgres
def test_new_people_and_their_own_password(client, team_owner, team_on):
    sign_in(client, "asha", PASSWORD)
    owner_login = login_of(client)
    with team_login.as_login(owner_login):
        sam, temporary = accounts.add_user(username="sam", role=Role.STAFF)
    role, secret = own_secret("sam", temporary)
    assert role == team_roles.person_role(team_on.name, sam.pk)
    with connect(team_on, role, secret) as conn:
        assert conn.execute("SELECT count(*) FROM core_user").fetchone()[0] == 2

    client.logout()
    assert sign_in(client, "sam", temporary).status_code == 302
    assert client.get("/").url.endswith("/settings/password/")  # must choose their own
    form = {"old_password": temporary, "new_password1": "short-one", "new_password2": "short-one"}
    assert "at least 12" in client.post("/settings/password/", form).content.decode()
    new = "tea-leaves-and-river-stones"
    form = {"old_password": temporary, "new_password1": new, "new_password2": new}
    assert client.post("/settings/password/", form).status_code == 302
    assert client.get("/").status_code == 200  # still signed in, on the new secret

    with pytest.raises(psycopg.OperationalError):
        connect(team_on, role, secret).close()  # the old one no longer works
    client.logout()
    assert sign_in(client, "sam", temporary).status_code == 200
    assert sign_in(client, "sam", new).status_code == 302


@needs_postgres
def test_switching_someone_off_ends_their_login(client, team_owner, team_on):
    sign_in(client, "asha", PASSWORD)
    owner_login = login_of(client)
    with team_login.as_login(owner_login):
        sam, temporary = accounts.add_user(username="sam", role=Role.STAFF)
    open_connection = connect(team_on, *own_secret("sam", temporary))
    with team_login.as_login(owner_login):
        accounts.update_user(
            sam,
            role=Role.STAFF,
            is_active=False,
            first_name="",
            last_name="",
            email="",
            by=team_owner,
        )
    assert team_roles.login_state(team_on, sam.pk) == "off"
    with pytest.raises(psycopg.OperationalError):
        open_connection.execute("SELECT 1")  # ended
    with pytest.raises(psycopg.OperationalError):
        connect(team_on, *own_secret("sam", temporary)).close()
    client.logout()
    assert sign_in(client, "sam", temporary).status_code == 200

    with team_login.as_login(owner_login):
        accounts.update_user(
            sam,
            role=Role.STAFF,
            is_active=True,
            first_name="",
            last_name="",
            email="",
            by=team_owner,
        )
    assert team_roles.login_state(team_on, sam.pk) == "on"


@needs_postgres
def test_resets_need_the_admin_login(client, team_owner, team_on):
    sign_in(client, "asha", PASSWORD)
    owner_login = login_of(client)
    with team_login.as_login(owner_login):
        sam, first = accounts.add_user(username="sam", role=Role.STAFF)
    owner_login.admin = None  # an Owner signed in on a computer without it
    with team_login.as_login(owner_login), pytest.raises(accounts.AccountError, match="admin"):
        accounts.reset_to_temporary(sam, by=team_owner)
    owner_login.admin = team_on
    with team_login.as_login(owner_login):
        second = accounts.reset_to_temporary(sam, by=team_owner)
    client.logout()
    assert sign_in(client, "sam", first).status_code == 200
    assert sign_in(client, "sam", second).status_code == 302


@needs_postgres
def test_owner_password_change_relocks_the_admin_login(client, team_owner, team_on):
    sign_in(client, "asha", PASSWORD)
    new = "a-whole-new-owner-passphrase"
    form = {"old_password": PASSWORD, "new_password1": new, "new_password2": new}
    assert client.post("/settings/password/", form).status_code == 302
    assert team_admin.unwrap(new, username="asha") == team_on
    assert team_admin.unwrap(PASSWORD, username="asha") is None
    client.logout()
    assert sign_in(client, "asha", new).status_code == 302
    assert login_of(client).admin == team_on


@needs_postgres
def test_recovery_key_works_through_the_admin_copy(client, team_owner, team_on):
    sign_in(client, "asha", PASSWORD)
    with team_login.as_login(login_of(client)):
        key = accounts.new_recovery_key(team_owner)
    client.logout()
    connections.close_all()
    request = RequestFactory().post("/accounts/password/recover/")
    with pytest.raises(accounts.AccountError, match="don't match"):
        accounts.recover(request, "asha", "AAAA-BBBB-CCCC-DDDD-EEEE", "whatever-long-pass")
    new = "recovered-and-much-longer"
    fresh = accounts.recover(request, "asha", key, new)
    assert fresh != key
    assert team_admin.unwrap(fresh, username="asha", kind=team_admin.RECOVERY) == team_on
    assert sign_in(client, "asha", new).status_code == 302
    assert login_of(client).admin == team_on


def test_restore_needs_the_admin_login(client, owner):
    from django.core.files.uploadedfile import SimpleUploadedFile

    client.force_login(owner)
    login = team_login.Login(
        role_name=connection.settings_dict["USER"] or "",
        secret=connection.settings_dict["PASSWORD"] or "",
        user_id=str(owner.pk),
        rank=int(Role.OWNER),
    )
    session = client.session
    session[team_login.SESSION_KEY] = team_login.hold(login)
    session.save()
    upload = SimpleUploadedFile("backup.zip", b"PK nothing")
    with (
        override_settings(SUITE_TEAM=TEAM),
        mock.patch("core.backup.restore") as restore,
    ):
        page = client.post(
            "/settings/backup/",
            {"action": "restore", "confirm": "yes", "file": upload},
            follow=True,
        )
    assert "admin login" in page.content.decode() and not restore.called


# --- step 7: the database follows roles ------------------------------------------------


@needs_postgres
def test_a_role_change_changes_what_the_login_may_do(client, team_owner, team_on):
    sign_in(client, "asha", PASSWORD)
    owner_login = login_of(client)
    with team_login.as_login(owner_login):
        sam, temporary = accounts.add_user(username="sam", role=Role.STAFF)
    secret = own_secret("sam", temporary)
    with connect(team_on, *secret) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute("SELECT count(*) FROM core_auditentry")  # Managers and Owners only
    with team_login.as_login(owner_login):
        accounts.update_user(
            sam,
            role=Role.MANAGER,
            is_active=True,
            first_name="",
            last_name="",
            email="",
            by=team_owner,
        )
    with connect(team_on, *secret) as conn:
        assert conn.execute("SELECT count(*) FROM core_auditentry").fetchone()[0] > 0
    owner_login.admin = None  # on a computer without the admin login
    with team_login.as_login(owner_login), pytest.raises(accounts.AccountError, match="admin"):
        accounts.update_user(
            sam,
            role=Role.STAFF,
            is_active=True,
            first_name="",
            last_name="",
            email="",
            by=team_owner,
        )


@needs_postgres
def test_only_your_own_password_hash_and_private_details(client, team_owner, team_on):
    from core.modules import enable
    from modules.people.models import Employee

    sign_in(client, "asha", PASSWORD)
    with team_login.as_login(login_of(client)):
        sam, temporary = accounts.add_user(username="sam", role=Role.STAFF)
    enable("people")
    Employee.objects.create(name="Sam", user=sam, personal_phone="111")
    asha = Employee.objects.create(name="Asha", user=team_owner, personal_phone="999")
    with connect(team_on, *own_secret("sam", temporary)) as conn:
        hashes = dict(
            conn.execute("SELECT username, orvel_gate.password_of(id) FROM core_user").fetchall()
        )
        assert hashes["sam"] and hashes["asha"] is None
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT password FROM core_user")
        conn.rollback()
        mine = conn.execute(
            "SELECT personal_phone FROM people_private("
            "(SELECT id FROM people_employee WHERE name = 'Sam'))"
        ).fetchall()
        assert mine == [("111",)]
        theirs = conn.execute("SELECT * FROM people_private(%s)", [asha.pk]).fetchall()
        assert theirs == []
    client.logout()
    sign_in(client, "sam", temporary)  # the app signs in on Sam's own login
    assert client.get("/settings/password/").status_code == 200


@needs_postgres
def test_own_password_changes_are_logged_and_the_log_stays_closed(client, team_owner, team_on):
    from dbaudit.models import Change

    sign_in(client, "asha", PASSWORD)
    with team_login.as_login(login_of(client)):
        sam, temporary = accounts.add_user(username="sam", role=Role.STAFF)
    client.logout()
    sign_in(client, "sam", temporary)
    new = "tea-leaves-and-river-stones"
    form = {"old_password": temporary, "new_password1": new, "new_password2": new}
    assert client.post("/settings/password/", form).status_code == 302
    role = team_roles.person_role(team_on.name, sam.pk)
    team_login.forget_all()  # read the log as the test's own (owner) login
    connections.close_all()
    logged = Change.objects.filter(table_name="orvel_gate.login", db_user=role)
    assert logged.filter(action="update").exists()  # change_own_login, by Sam's login
    with connect(team_on, *own_secret("sam", new)) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT count(*) FROM dbaudit_change")
        conn.rollback()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("DELETE FROM dbaudit_change")
