"""On Postgres, every test-client request by a signed-in user runs as that
user's own database role, under team mode's grants (core.testing). So every
view test also checks that the database allows what the app does for that
role. SUITE_TEST_AS_LOGINS=0 switches it off; a test marked
`database_owner` runs as the database owner with the usual settings (work
that team mode does as the admin login, such as restoring a backup, or a
test of database sessions, which team mode doesn't use)."""

import os

import pytest

AS_LOGINS = (os.environ.get("DATABASE_URL") or "").startswith(
    ("postgres://", "postgresql://")
) and os.environ.get("SUITE_TEST_AS_LOGINS", "1") != "0"


@pytest.fixture(scope="session")
def django_db_setup(django_db_setup, django_db_blocker):
    if not AS_LOGINS:
        yield
        return
    from django.db import connection

    from core import team_roles, testing

    with django_db_blocker.unblock():
        testing.ensure_team_groups()  # committed once; tests reuse it
    yield
    with django_db_blocker.unblock():
        prefix = team_roles.member_role(connection.settings_dict["NAME"]).removesuffix("member")
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT rolname FROM pg_roles WHERE starts_with(rolname, %s) "
                "ORDER BY rolcanlogin DESC, rolname DESC",
                [prefix],
            )
            for (role,) in cursor.fetchall():
                cursor.execute(f'DROP OWNED BY "{role}"')
                cursor.execute(f'DROP ROLE "{role}"')


@pytest.fixture(autouse=True)
def _requests_as_database_logins(request, tmp_path_factory):
    if (
        not AS_LOGINS
        or "django_db_setup" not in request.fixturenames
        or request.node.get_closest_marker("database_owner")
    ):
        yield
        return
    from axes.handlers.proxy import AxesProxyHandler
    from django.conf import settings
    from django.contrib.auth import SESSION_KEY, get_user_model
    from django.contrib.sessions.backends.file import SessionStore
    from django.db import connection
    from django.test import Client, override_settings

    from core import testing

    original = Client.request

    def request_as_login(client, **req):
        user_id = client.session.get(SESSION_KEY) if client.cookies else None
        if not user_id or getattr(settings, "SUITE_TEAM", None) or not connection.in_atomic_block:
            return original(client, **req)
        user = get_user_model()._base_manager.filter(pk=user_id).first()
        if user is None:
            return original(client, **req)
        # Team mode counts sign-ins in memory: nobody may write axes' tables.
        try:
            with override_settings(AXES_HANDLER="axes.handlers.cache.AxesCacheHandler"):
                AxesProxyHandler.get_implementation(force=True)
                with testing.as_database_login(user):
                    return original(client, **req)
        finally:
            AxesProxyHandler.get_implementation(force=True)

    def forget_session_folder():  # the file backend remembers it
        if "_storage_path" in SessionStore.__dict__:
            delattr(SessionStore, "_storage_path")

    # Team mode keeps sessions in files: the database grants nobody django_session.
    sessions = tmp_path_factory.mktemp("sessions")
    forget_session_folder()
    with override_settings(
        SESSION_ENGINE="django.contrib.sessions.backends.file", SESSION_FILE_PATH=str(sessions)
    ):
        Client.request = request_as_login
        try:
            yield
        finally:
            Client.request = original
            forget_session_folder()
