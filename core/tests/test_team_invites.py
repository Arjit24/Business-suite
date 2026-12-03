"""Team mode (Phase 7 step 9): inviting a computer, and switching people off.

The first tests need no database server; the rest run on Postgres (fixtures
in conftest.py)."""

from datetime import timedelta
from unittest import mock

import psycopg
import pytest
from django.db import OperationalError
from django.test import RequestFactory, override_settings
from django.utils import timezone

from core import accounts, team, team_invites, team_login, team_roles, team_views
from core.models import AuditEntry, TeamInvite, User
from core.roles import Role
from core.tests.conftest import PASSWORD, needs_postgres
from core.tests.test_team_logins import connect, login_of, own_secret, sign_in

INVITE = team_invites.Invite(
    host="ep-x.neon.tech",
    port=5432,
    name="neondb",
    gate_role="neondb_gate",
    gate_password="gate-secret-password",
    secret="the-one-time-secret",
    options={"channel_binding": "require"},
)


# --- without a database server -------------------------------------------------------


def test_codes_round_trip_and_hide_their_secrets():
    code = team_invites.encode(INVITE)
    assert code.startswith(team_invites.PREFIX)
    assert team_invites.decode(code) == INVITE
    assert team_invites.decode(code).options == {"channel_binding": "require"}
    wrapped = "\n  ".join(code[i : i + 40] for i in range(0, len(code), 40))
    assert team_invites.decode(f"  {wrapped}\n") == INVITE  # a mail program wrapped it
    assert "gate-secret" not in repr(INVITE) and "one-time" not in repr(INVITE)


@pytest.mark.parametrize(
    "broken",
    [
        "",
        "hello",
        "postgresql://user:pw@host/db",
        "cut-short",
        "one-letter-changed",
        "ORVEL1-!!!",
    ],
)
def test_mistyped_codes_are_caught_before_connecting(broken):
    code = team_invites.encode(INVITE)
    if broken == "cut-short":
        broken = code[:-5]
    elif broken == "one-letter-changed":
        middle = len(code) // 2
        broken = code[:middle] + ("A" if code[middle] != "A" else "B") + code[middle + 1 :]
    with (
        mock.patch.object(team, "_connect", side_effect=AssertionError("no connection")),
        pytest.raises(team.TeamError) as error,
    ):
        team_invites.use(broken, "/nowhere")
    assert str(error.value) == team_invites.MISTYPED


def test_invites_need_team_mode(db):
    owner = User.objects.create_user("asha", password=PASSWORD)
    with pytest.raises(team.TeamError, match="team mode"):
        team_invites.create(owner)
    assert not TeamInvite.objects.exists()


def test_setup_page_offers_to_join_only_on_the_desktop(client, db, tmp_path):
    with override_settings(SUITE_REQUIRE_SETUP=True):
        from core import setup

        setup.forget()
        assert "Join a team" not in client.get("/setup/").content.decode()
        with override_settings(SUITE_TEAM_DIR=tmp_path):
            page = client.get("/setup/").content.decode()
            assert "Join a team" in page
            response = client.post("/setup/", {"action": "join", "invite": "nonsense"}, follow=True)
        assert "Copy it again from the Owner" in response.content.decode()
        assert not (tmp_path / team.CONFIG_NAME).exists()
        setup.forget()


def test_a_refused_login_signs_the_person_out():
    login = team_login.Login(role_name="sam_role", secret="x", user_id="u1")
    refused = OperationalError('role "sam_role" is not permitted to log in')
    request = RequestFactory().get("/")
    request.session = mock.MagicMock()
    with override_settings(SUITE_TEAM={"host": "h", "name": "db"}):
        assert not team_views.login_refused(refused)  # nobody signed in
        reset = team_login.activate(login)
        try:
            assert team_views.login_refused(refused)
            assert not team_views.login_refused(OperationalError("server closed the connection"))
            try:
                raise refused
            except OperationalError:
                response = team_views.server_error(request)
        finally:
            team_login.deactivate(reset)
    assert response.status_code == 302 and "/accounts/login/" in response["Location"]
    request.session.flush.assert_called_once()


# --- on Postgres --------------------------------------------------------------------------


@pytest.fixture
def signed_in_owner(client, team_owner):
    assert sign_in(client, "asha", PASSWORD).status_code == 302
    return login_of(client)


@needs_postgres
def test_invite_a_computer(client, team_owner, team_on, signed_in_owner, tmp_path):
    from django.conf import settings

    page = client.post("/settings/users/invite/")
    assert page.status_code == 200
    code = page.context["code"]
    invite = team_invites.decode(code)
    assert (invite.host, invite.name) == (team_on.host, team_on.name)
    assert invite.gate_role == settings.SUITE_TEAM["gate_role"]

    with team_login.as_login(signed_in_owner):
        row = TeamInvite.objects.get()
        made = AuditEntry.objects.get(object_type="core.teaminvite", action="create")
    assert row.code_hash == team_invites.code_hash(invite.secret)
    assert invite.secret not in str(made.changes)  # only "changed", never the hash
    assert row.created_by_label == "asha" and row.used_at is None
    assert "Invites waiting" in client.get("/settings/users/").content.decode()

    # The new computer: not in team mode, only the code.
    new_dir = tmp_path / "new-computer"
    new_dir.mkdir()
    with override_settings(SUITE_TEAM=None):
        assert team_invites.use(code, new_dir) == "Asha Tea House"
    config = team.load_config(new_dir)
    assert config["host"] == team_on.host and config["name"] == team_on.name
    assert config["gate_role"] == invite.gate_role
    assert config["gate_password"] == invite.gate_password
    assert config["business"] == "Asha Tea House"

    with team_login.as_login(signed_in_owner):
        row.refresh_from_db()
        used = AuditEntry.objects.filter(object_type="core.teaminvite", object_id=str(row.pk))
        labels = sorted(e.object_label for e in used)
    assert row.used_at is not None and row.used_on == team_invites.computer_name()
    assert "Team invite used to join a computer" in labels

    # Works once.
    again = tmp_path / "third-computer"
    again.mkdir()
    with pytest.raises(team.TeamError) as error:
        team_invites.use(code, again)
    assert str(error.value) == team_invites.USED
    assert not (again / team.CONFIG_NAME).exists()
    with team_login.as_login(signed_in_owner):
        assert AuditEntry.objects.filter(object_label="Team invite refused (used)").exists()


@needs_postgres
def test_expired_cancelled_and_unknown_codes(client, team_owner, signed_in_owner, tmp_path):
    with team_login.as_login(signed_in_owner):
        old = team_invites.create(team_owner)
        TeamInvite.objects.update(expires_at=timezone.now() - timedelta(minutes=1))
        cancelled = team_invites.create(team_owner)
        team_invites.cancel(TeamInvite.objects.get(expires_at__gt=timezone.now()))
        assert not team_invites.waiting().exists()
    for code in (old, cancelled):
        with pytest.raises(team.TeamError) as error:
            team_invites.use(code, tmp_path)
        assert str(error.value) == team_invites.EXPIRED

    forged = team_invites.encode(
        team_invites.Invite(**{**vars(team_invites.decode(old)), "secret": "made-up"})
    )
    with pytest.raises(team.TeamError) as error:
        team_invites.use(forged, tmp_path)
    assert str(error.value) == team_invites.UNKNOWN

    wrong_gate = team_invites.encode(
        team_invites.Invite(**{**vars(team_invites.decode(old)), "gate_password": "nope"})
    )
    with pytest.raises(team.TeamError) as error:
        team_invites.use(wrong_gate, tmp_path)
    assert str(error.value) == team_invites.OUT_OF_DATE
    assert not (tmp_path / team.CONFIG_NAME).exists()


@needs_postgres
def test_gate_can_use_invites_but_not_read_them(team_owner, team_on):
    from django.conf import settings

    gate = settings.SUITE_TEAM
    with connect(team_on, gate["gate_role"], gate["gate_password"]) as conn:
        assert conn.execute("SELECT status FROM orvel_gate.use_invite('x', 'y')").fetchone() == (
            "unknown",
        )
        for table in ("core_teaminvite", "core_auditentry"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(f"SELECT * FROM {table}")  # noqa: S608


@needs_postgres
def test_users_page_shows_login_states_and_switches_off(
    client, team_owner, team_on, signed_in_owner
):
    with team_login.as_login(signed_in_owner):
        sam, temporary = accounts.add_user(username="sam", role=Role.STAFF)
        kim, _ = accounts.add_user(username="kim", role=Role.STAFF)
    team_roles.drop_login(team_on, kim.pk)  # e.g. after restoring a backup
    page = client.get("/settings/users/")
    states = {r["user"].username: r["login"][0] for r in page.context["rows"]}
    assert states == {"asha": "Active", "sam": "Active", "kim": "Needs a password reset"}

    open_connection = connect(team_on, *own_secret("sam", temporary))
    response = client.post(f"/settings/users/{sam.pk}/", {"action": "switch_off"}, follow=True)
    assert "sam is switched off" in response.content.decode()
    assert "1 open connection ended" in response.content.decode()
    with pytest.raises(psycopg.OperationalError):
        open_connection.execute("SELECT 1")
    with pytest.raises(psycopg.OperationalError):
        connect(team_on, *own_secret("sam", temporary)).close()
    with team_login.as_login(signed_in_owner):
        assert not User.objects.get(pk=sam.pk).is_active
    states = {
        r["user"].username: r["login"][0] for r in client.get("/settings/users/").context["rows"]
    }
    assert states["sam"] == "Switched off"

    # Not yourself, and not the last Owner.
    response = client.post(
        f"/settings/users/{team_owner.pk}/", {"action": "switch_off"}, follow=True
    )
    assert "switch off your own account" in response.content.decode()


@needs_postgres
def test_only_owners_reach_invites(team_owner, team_on, signed_in_owner):
    with team_login.as_login(signed_in_owner):
        sam, temporary = accounts.add_user(username="sam", role=Role.MANAGER)
        team_invites.create(team_owner)
    with (
        connect(team_on, *own_secret("sam", temporary)) as conn,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        conn.execute("SELECT count(*) FROM core_teaminvite")
