"""Fixtures for team mode tests on Postgres (when DATABASE_URL points at one):
the test database gets the gate and member logins, and people sign in as
their own login, as in team mode."""

import os

import pytest
from axes.handlers.proxy import AxesProxyHandler
from django.db import connection, connections
from django.test import override_settings

from core import team, team_admin, team_login, team_roles
from core.models import BusinessProfile, User
from core.roles import Role, assign_role

PASSWORD = "correct-horse-battery-staple"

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
        _forget_session_folder()
        yield admin
    AxesProxyHandler.get_implementation(force=True)
    _forget_session_folder()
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


def _forget_session_folder():
    """Django's file sessions remember the first folder they used; each test
    has its own."""
    import contextlib

    from django.contrib.sessions.backends.file import SessionStore

    with contextlib.suppress(AttributeError):
        del SessionStore._storage_path
