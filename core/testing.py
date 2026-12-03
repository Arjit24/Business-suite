"""Test helpers for team mode's database grants (Phase 7 step 7).

`as_database_login(user)` runs the code inside as `user`'s own Postgres
login would, without passwords: it gives the test database the team groups
and grants (core.db_grants), makes a login role for the user with the groups
their role gives, and `SET ROLE`s to it. Privileges and row-level security
then apply exactly as they would to that person in team mode, while the
test's transaction (and its data) stays the same.

The root conftest.py wraps every test-client request by a signed-in user in
it on Postgres, so the whole test suite checks that the app's own flows work
under the grants. Set SUITE_TEST_AS_LOGINS=0 to switch that off.

Postgres only. The role statements go through the raw connection, so they
don't count in `assertNumQueries`.
"""

import contextlib

from django.db import connection

from core import db_grants, team_roles

_SALT = "test-no-password"


def _raw(statement, params=None):
    connection.ensure_connection()
    return connection.connection.execute(statement, params)


def _exists(role: str) -> bool:
    return _raw("SELECT 1 FROM pg_roles WHERE rolname = %s", [role]).fetchone() is not None


def dbname() -> str:
    return connection.settings_dict["NAME"]


def ensure_team_groups() -> None:
    """The member group and everything core.db_grants makes, in the test
    database (inside the current transaction, unless none is open)."""
    member = team_roles.member_role(dbname())
    if not _exists(member):
        _raw(f"CREATE ROLE {db_grants.q(member)} NOLOGIN")
        _raw(f"GRANT USAGE ON SCHEMA orvel_gate TO {db_grants.q(member)}")
        db_grants.apply(_Raw(), dbname())


class _Raw:
    def execute(self, statement, params=None):
        return _raw(statement, params)


def login_role(user) -> str:
    """A NOLOGIN role standing in for `user`'s login, with their groups."""
    ensure_team_groups()
    name = dbname()
    role = team_roles.person_role(name, user.pk)
    if not _exists(role):
        _raw(
            f"CREATE ROLE {db_grants.q(role)} NOLOGIN IN ROLE "
            f"{db_grants.q(team_roles.member_role(name))}"
        )
    _raw(
        "INSERT INTO orvel_gate.login "
        "(username, role_name, salt, time_cost, memory_cost, parallelism, user_id) "
        "VALUES (%s, %s, %s, 1, 1, 1, %s) ON CONFLICT (username) DO UPDATE "
        "SET role_name = EXCLUDED.role_name, user_id = EXCLUDED.user_id",
        [user.get_username().lower(), role, _SALT, str(user.pk)],
    )
    db_grants.sync_login(_Raw(), name, role, user.pk)
    return role


@contextlib.contextmanager
def as_database_login(user):
    role = login_role(user)
    _raw(f"SET ROLE {db_grants.q(role)}")
    connection.person_override = True
    try:
        yield role
    finally:
        connection.person_override = None
        with contextlib.suppress(Exception):  # an aborted transaction resets it anyway
            _raw("RESET ROLE")


class _SessionRequest:
    def __init__(self, session):
        self.session = session


def unlock_keys(client, user, password: str):
    """Open `user`'s key pair (core.user_keys) for the client's session, as
    signing in through the form does; force_login doesn't. Sign the client
    in first. Returns the Held keys."""
    from core import user_keys

    session = client.session
    held = user_keys.unlock(_SessionRequest(session), user, password)
    session.save()
    return held
