"""Team mode (core.team): settings, the keychain, the setup page and the
"can't reach your database" page. The tests that need a real Postgres server
run when DATABASE_URL (or SUITE_TEST_TEAM_URL) points at one."""

import json
import os
import stat
import subprocess
import sys
import uuid
from pathlib import Path
from unittest import mock

import certifi
import keyring
import pytest
from django.conf import settings
from django.contrib.auth.decorators import login_not_required
from django.db import OperationalError
from django.test import Client, override_settings
from django.urls import path
from keyring.backend import KeyringBackend

from core import team, team_views
from core.models import BusinessProfile, User
from core.roles import Role, assign_role

NEON = (
    "psql 'postgresql://neondb_owner:s3cret-Pass@ep-quiet-sun-123.eu-central-1.aws.neon.tech"
    "/neondb?sslmode=require&channel_binding=require'"
)


class MemoryKeyring(KeyringBackend):
    priority = 1

    def __init__(self):
        super().__init__()
        self.items = {}

    def get_password(self, service, username):
        return self.items.get((service, username))

    def set_password(self, service, username, password):
        self.items[(service, username)] = password

    def delete_password(self, service, username):
        self.items.pop((service, username), None)


@pytest.fixture
def chain():
    previous = keyring.get_keyring()
    memory = MemoryKeyring()
    keyring.set_keyring(memory)
    yield memory
    keyring.set_keyring(previous)


# --- the connection string -----------------------------------------------------


def test_parse_neon_snippet():
    target = team.parse(NEON)
    assert target.host == "ep-quiet-sun-123.eu-central-1.aws.neon.tech"
    assert target.port == 5432
    assert target.name == "neondb"
    assert target.user == "neondb_owner"
    assert target.password == "s3cret-Pass"
    assert target.options == {"channel_binding": "require"}  # sslmode is ours to set
    assert target.where == "ep-quiet-sun-123.eu-central-1.aws.neon.tech/neondb"
    assert "s3cret" not in repr(target)


def test_parse_port_and_escapes():
    target = team.parse("postgres://me:p%40ss@db.example.com:6543/my%20db")
    assert (target.port, target.password, target.name) == (6543, "p@ss", "my db")
    assert target.where == "db.example.com:6543/my db"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "mysql://u:p@host/db",
        "postgresql://u@host/db",  # no password
        "postgresql://u:p@host/",  # no database
        "postgresql://u:p@host:port/db",
    ],
)
def test_parse_refuses(text):
    with pytest.raises(team.TeamError):
        team.parse(text)


def test_connection_checks_the_certificate():
    options = team.connect_options("ep-x.aws.neon.tech", {"channel_binding": "require"})
    assert options["sslmode"] == "verify-full"
    assert options["sslrootcert"] == certifi.where()
    assert options["channel_binding"] == "require"
    assert team.connect_options("127.0.0.1")["sslmode"] == "prefer"
    assert "sslrootcert" not in team.connect_options("localhost")


# --- team.json and the keychain ------------------------------------------------


def test_config_has_no_password(tmp_path, chain):
    target = team.parse(NEON)
    team.save_config(tmp_path, target)
    team.store_secret(target)
    file = tmp_path / "team.json"
    assert "s3cret" not in file.read_text()
    assert stat.S_IMODE(file.stat().st_mode) == 0o600
    config = team.load_config(tmp_path)
    assert config["host"] == target.host and config["name"] == "neondb"
    assert config["gate_role"] == ""

    db = team.database_settings(config)
    assert db["ENGINE"] == "django.db.backends.postgresql"
    assert (db["USER"], db["PASSWORD"]) == ("neondb_owner", "s3cret-Pass")
    assert db["CONN_MAX_AGE"] > 0 and db["CONN_HEALTH_CHECKS"] is True
    assert db["OPTIONS"]["sslmode"] == "verify-full"

    team.remove_config(tmp_path)
    assert not file.exists()
    assert chain.items == {}


def test_without_a_keychain_entry_it_uses_the_gate_login(tmp_path, chain):
    (tmp_path / "team.json").write_text(json.dumps({"host": "h", "name": "d", "gate_role": "g"}))
    db = team.database_settings(team.load_config(tmp_path))
    assert (db["USER"], db["PASSWORD"]) == ("g", "")


def test_load_config(tmp_path):
    assert team.load_config(tmp_path) is None
    (tmp_path / "team.json").write_text("{nope")
    with pytest.raises(team.TeamError):
        team.load_config(tmp_path)
    (tmp_path / "team.json").write_text(json.dumps({"host": "h"}))
    with pytest.raises(team.TeamError):
        team.load_config(tmp_path)


def _desktop_database(data_dir) -> dict:
    code = (
        "import json, suite.settings.desktop as s; "
        "db = s.DATABASES['default']; "
        "print(json.dumps({'engine': db['ENGINE'], 'options': db.get('OPTIONS', {}),"
        " 'team': s.SUITE_TEAM}))"
    )
    env = os.environ | {
        "SUITE_DATA_DIR": str(data_dir),
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
    }
    out = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code],
        env=env,
        cwd=settings.BASE_DIR,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(out.stdout)


def test_desktop_settings_switch_on_team_json(tmp_path):
    found = _desktop_database(tmp_path)
    assert found["engine"] == "django.db.backends.sqlite3"
    assert found["team"] is None

    team.save_config(tmp_path, team.parse(NEON))
    found = _desktop_database(tmp_path)
    assert found["engine"] == "django.db.backends.postgresql"
    assert found["options"]["sslmode"] == "verify-full"
    assert found["team"]["name"] == "neondb"


# --- the setup page ------------------------------------------------------------


@pytest.fixture
def owner(db):
    user = User.objects.create_user("asha", password="correct-horse-battery-staple")
    assign_role(user, Role.OWNER)
    profile = BusinessProfile.get()
    profile.name = "Asha Tea House"
    profile.save()
    return user


@pytest.fixture
def team_dir(tmp_path):
    with override_settings(SUITE_TEAM_DIR=tmp_path, SUITE_TEAM=None):
        yield tmp_path


def _probe(state=team.EMPTY, **kwargs):
    return team.Probe(
        target=team.parse(NEON),
        round_trip_ms=kwargs.pop("round_trip_ms", 21.5),
        server_version="17.2",
        state=state,
        **kwargs,
    )


def test_only_owners(client, db, team_dir):
    staff = User.objects.create_user("sam", password="x")
    assign_role(staff, Role.MANAGER)
    client.force_login(staff)
    assert client.get("/settings/team/").status_code == 403


def test_not_on_servers(client, owner):
    client.force_login(owner)
    page = client.get("/settings/team/").content.decode()
    assert "Team mode is for the desktop app" in page
    assert "Team mode</span>" not in page  # no menu entry


def test_test_then_move_in(client, owner, team_dir, chain):
    client.force_login(owner)
    page = client.get("/settings/team/").content.decode()
    assert "Paste the connection string" in page and "/settings/team/neon/" in page

    with mock.patch.object(team, "probe", return_value=_probe(round_trip_ms=140)) as probe:
        page = client.post("/settings/team/", {"action": "test", "connection": NEON})
    page = page.content.decode()
    assert probe.call_args.args[0].password == "s3cret-Pass"
    assert "The database is empty" in page and "Move my data in" in page
    assert "pages will feel slow" in page
    assert "s3cret" not in page

    with mock.patch.object(team, "move_in", return_value=Path("before-team-x.zip")) as move:
        page = client.post("/settings/team/", {"action": "move_in", "confirm": "yes"})
    assert move.call_args.args[0].password == "s3cret-Pass"
    assert move.call_args.args[1] == team_dir
    assert "Close Orvel and open it again" in page.content.decode()

    # The tested string is gone once used.
    page = client.post("/settings/team/", {"action": "move_in", "confirm": "yes"}, follow=True)
    assert "Test the connection again" in page.content.decode()


def test_join_existing_business(client, owner, team_dir, chain):
    client.force_login(owner)
    found = _probe(team.ORVEL, business="Asha Tea House", has_business=True)
    with mock.patch.object(team, "probe", return_value=found):
        page = client.post("/settings/team/", {"action": "test", "connection": NEON})
        assert "already holds <strong>Asha Tea House" in page.content.decode()
        page = client.post("/settings/team/", {"action": "join", "confirm": "yes"})
    assert "Close Orvel and open it again" in page.content.decode()
    assert team.load_config(team_dir)["name"] == "neondb"
    assert "s3cret-Pass" in next(iter(chain.items.values()))
    assert "s3cret" not in (team_dir / "team.json").read_text()

    # Until the app restarts, it says so instead of offering anything.
    page = client.get("/settings/team/").content.decode()
    assert "Close Orvel and open it again" in page and "Test the connection" not in page


def test_newer_or_foreign_databases_are_refused(client, owner, team_dir, chain):
    client.force_login(owner)
    newer = _probe(team.ORVEL, business="B", has_business=True, newer_migrations=True)
    with mock.patch.object(team, "probe", return_value=newer):
        page = client.post("/settings/team/", {"action": "test", "connection": NEON})
        assert "Update Orvel on this computer" in page.content.decode()
        page = client.post("/settings/team/", {"action": "join", "confirm": "yes"}, follow=True)
    assert "newer version" in page.content.decode()
    assert team.load_config(team_dir) is None

    with mock.patch.object(team, "probe", return_value=_probe(team.OTHER, tables=3)):
        page = client.post("/settings/team/", {"action": "test", "connection": NEON})
    assert "3 other tables" in page.content.decode()


def test_bad_strings_and_unreachable_servers_show_a_message(client, owner, team_dir):
    client.force_login(owner)
    page = client.post("/settings/team/", {"action": "test", "connection": "nonsense"}, follow=True)
    assert "isn&#x27;t a PostgreSQL connection string" in page.content.decode()
    target = "postgresql://u:hidden-pw@127.0.0.1:1/none"
    page = client.post("/settings/team/", {"action": "test", "connection": target}, follow=True)
    text = page.content.decode()
    assert "Couldn" in text and "hidden-pw" not in text


def test_leave(client, owner, team_dir, chain):
    target = team.parse(NEON)
    config = team.save_config(team_dir, target)
    team.store_secret(target)
    client.force_login(owner)
    with (
        override_settings(SUITE_TEAM=config),
        mock.patch.object(team_views, "_current_round_trip", return_value=12.0),
    ):
        page = client.get("/settings/team/").content.decode()
        assert "Leave team mode" in page and "12.0 ms" in page
        page = client.post("/settings/team/", {"action": "leave", "confirm": "yes"})
    assert "will use its own data again" in page.content.decode()
    assert team.load_config(team_dir) is None and chain.items == {}


def test_neon_guide(client, owner, team_dir):
    client.force_login(owner)
    page = client.get("/settings/team/neon/").content.decode()
    assert "connection pooling off" in page


# --- can't reach the database ----------------------------------------------------


@login_not_required
def _drops(request):
    raise OperationalError("server closed the connection unexpectedly")


urlpatterns = [path("drops/", _drops)]
handler500 = "core.team_views.server_error"


@override_settings(ROOT_URLCONF=__name__, SUITE_REQUIRE_SETUP=False)
def test_unreachable_page_in_team_mode(db):
    client = Client(raise_request_exception=False)
    with override_settings(SUITE_TEAM={"host": "ep-x.neon.tech", "name": "neondb"}):
        response = client.get("/drops/")
    assert response.status_code == 503
    assert response["Retry-After"] == str(team_views.RETRY_SECONDS)
    page = response.content.decode()
    assert "Can&#x27;t reach your database" in page or "Can't reach your database" in page
    assert 'http-equiv="refresh"' in page and "ep-x.neon.tech" in page

    response = client.get("/drops/")  # not in team mode: an ordinary server error
    assert response.status_code == 500


# --- with a real Postgres server ----------------------------------------------------


def _server_url() -> str | None:
    url = os.environ.get("SUITE_TEST_TEAM_URL") or os.environ.get("DATABASE_URL") or ""
    return url if url.startswith(("postgres://", "postgresql://")) else None


needs_postgres = pytest.mark.skipif(
    _server_url() is None, reason="needs DATABASE_URL or SUITE_TEST_TEAM_URL for Postgres"
)


@pytest.fixture
def empty_database():
    """A new, empty database on the test server, dropped afterwards."""
    from urllib.parse import unquote, urlsplit

    import psycopg

    parts = urlsplit(_server_url())
    name = f"orvel_team_{uuid.uuid4().hex[:10]}"
    admin = dict(
        host=parts.hostname,
        port=parts.port or 5432,
        user=unquote(parts.username or ""),
        password=unquote(parts.password or ""),
        dbname=parts.path.lstrip("/") or "postgres",
        autocommit=True,
    )
    with psycopg.connect(**admin) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    yield team.Target(admin["host"], admin["port"], name, admin["user"], admin["password"])
    with psycopg.connect(**admin) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@needs_postgres
def test_probe_move_in_and_join(owner, empty_database, tmp_path, chain):
    from contacts import services as contacts
    from core.modules import enable

    enable("contacts")
    contacts.create_contact(kind="company", name="Acme Traders", is_customer=True)
    target = empty_database

    found = team.probe(target)
    assert found.state == team.EMPTY and found.can_move_in and found.can_create
    assert found.round_trip_ms >= 0 and found.server_version

    saved = team.move_in(target, tmp_path, user=owner)
    assert saved.name.startswith(team.BEFORE_TEAM_PREFIX)
    assert team.load_config(tmp_path)["name"] == target.name

    found = team.probe(target)
    assert found.state == team.ORVEL and found.business == "Asha Tea House"
    assert found.has_business and not found.newer_migrations

    import psycopg

    with psycopg.connect(
        host=target.host,
        port=target.port,
        dbname=target.name,
        user=target.user,
        password=target.password,
    ) as conn:
        names = [r[0] for r in conn.execute("SELECT name FROM contacts_contact")]
        moved = conn.execute(
            "SELECT count(*) FROM core_auditentry WHERE object_type = 'team_mode'"
        ).fetchone()[0]
        users = [r[0] for r in conn.execute("SELECT username FROM core_user")]
        logged = " ".join(str(r[0]) for r in conn.execute("SELECT changes FROM core_auditentry"))
    assert names == ["Acme Traders"] and users == ["asha"] and moved == 1
    if target.password:
        assert target.password not in logged

    with pytest.raises(team.TeamError, match="isn't empty"):
        team.move_in(target, tmp_path)

    team.leave(tmp_path)
    assert team.join(target, tmp_path).business == "Asha Tea House"

    with psycopg.connect(
        host=target.host,
        port=target.port,
        dbname=target.name,
        user=target.user,
        password=target.password,
        autocommit=True,
    ) as conn:
        conn.execute(
            "INSERT INTO django_migrations (app, name, applied) "
            "VALUES ('core', '9999_from_the_future', now())"
        )
    with pytest.raises(team.TeamError, match="newer version"):
        team.join(target, tmp_path)


@needs_postgres
def test_probe_other_database(empty_database):
    import psycopg

    target = empty_database
    with psycopg.connect(
        host=target.host,
        port=target.port,
        dbname=target.name,
        user=target.user,
        password=target.password,
        autocommit=True,
    ) as conn:
        conn.execute("CREATE TABLE invoices (id int)")
    found = team.probe(target)
    assert found.state == team.OTHER and found.tables == 1 and not found.can_move_in
