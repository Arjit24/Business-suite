"""Team mode: signing in as your own database login (see core.team_login).

`TeamBackend` replaces Django's ModelBackend in team mode. It first proves
the password to the database (a connection as the person's login); a refused
connection is a wrong password, and since every backend then returns None,
Django sends `user_login_failed` and django-axes counts it. Only then does
the normal check run, as that login (password hash; the two-step code comes
after, as on any install).

After signing in, `check_database` makes sure this version of Orvel and the
database agree: a database from a newer Orvel is refused, and one that needs
updating is migrated if the person signing in is an Owner whose admin
connection is on this computer, otherwise the sign-in is refused with a
message saying the Owner needs to sign in first.
"""

import contextlib
import logging

from django.contrib.auth.backends import ModelBackend

from core import team, team_admin, team_login

log = logging.getLogger(__name__)

NEEDS_UPDATE = (
    "This computer has a newer Orvel than your team's database. The Owner needs to sign in "
    "once, on the computer where team mode was set up, to update the database. Then try again."
)


class TeamBackend(ModelBackend):
    def authenticate(self, request, username=None, password=None, **kwargs):
        if username is None or password is None or not team.is_on():
            return None
        login = team_login.open_login(username, password)
        if login is None:
            return None
        reset = team_login.activate(login)  # the rest of this request runs as them
        user = super().authenticate(request, username=username, password=password, **kwargs)
        if user is None:
            team_login.deactivate(reset)
            return None
        from core.roles import Role, get_role

        role = get_role(user)
        login.user_id = str(user.pk)
        login.rank = int(role or 0)
        if role == Role.OWNER:
            login.admin = team_admin.unwrap(password, username=user.get_username())
        if request is not None:
            request.team_login = login
        return user


def check_database(login: team_login.Login) -> str | None:
    """None if the database is ready for this version; otherwise why not."""
    from core import schema_guard

    try:
        schema_guard.refuse_if_too_new()
    except schema_guard.DatabaseTooNew as error:
        return str(error)
    if not schema_guard.pending_migrations():
        return None
    if login.admin is None:
        return NEEDS_UPDATE
    update_database(login.admin)
    return None


def update_database(admin) -> None:
    """Migrate the team database once (core.schema_guard), as the admin login,
    then let the member group use any new tables."""
    from django.core.management import call_command

    from core import backup, schema_guard, team_roles

    def migrate():
        snapshot = backup.snapshot_before_update()
        if snapshot:
            log.info("Saved %s before updating the team database", snapshot.name)
        call_command("migrate", interactive=False, verbosity=0)

    with team_login.acting_as(admin.user, admin.password):
        schema_guard.prepare(migrate)
    with team._connect(admin) as conn:
        team_roles.grant_tables(conn, admin.name)


@contextlib.contextmanager
def background(min_rank: int):
    """Run background work (daily jobs, automatic backups) as someone signed
    in on this install with at least `min_rank`. Yields False, and the work
    should be skipped, when nobody is. Outside team mode it just yields True."""
    if not team.is_on():
        yield True
        return
    found = team_login.signed_in(min_rank)
    if not found:
        yield False
        return
    with team_login.as_login(found[0]):
        yield True
