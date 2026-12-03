"""Team mode: turn the db_access declarations into Postgres grants.

Postgres only, and only in a database that has team logins (core.team_roles:
the `<db>_member` group exists); elsewhere `apply` does nothing.

Group roles (none can log in), all named after the database like the logins:

- `<db>_owner`, `<db>_manager`, `<db>_staff`: one per Orvel role. A person's
  login is a member of the group of each role group (Django `Group`) they're
  in; superusers count as Owners.
- `<db>_p_<app>_<codename>`: one per manifest permission. A role group is a
  member of the permission groups its Django group has, and a person of the
  ones given to them directly, so the database follows `has_perm` exactly.
- `<db>_member` (from step 6): every person's login.

`apply` makes everything match the declarations and the current roles: it
first takes away every privilege on the app's tables from these roles, then
grants what's declared, so nothing drifts and a new table (after a migration)
is closed until it's declared. It runs after every `migrate` in team mode
(post_migrate, as the admin login), from `manage.py db_grants`, and when the
team logins are installed. `sync_person` changes one person's memberships
when an Owner changes their role.
"""

import hashlib
import logging

from django.db import connection

from core import team_roles
from core.db_access import EVERYONE, NOBODY, collect, model_for, permission_names
from core.roles import Role

log = logging.getLogger(__name__)

POLICY_PREFIX = "orvel_"
MAX_NAME = 63  # Postgres identifiers


def q(name: str) -> str:
    """A quoted identifier."""
    return '"' + name.replace('"', '""') + '"'


def literal(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


# --- names -----------------------------------------------------------------------------


def role_group(dbname: str, role: Role) -> str:
    return f"{team_roles._base(dbname)}_{role.name.lower()}"


def permission_group(dbname: str, permission: str) -> str:
    name = f"{team_roles._base(dbname)}_p_{permission.replace('.', '_')}"
    if len(name) <= MAX_NAME:
        return name
    digest = hashlib.sha1(permission.encode()).hexdigest()[:8]  # noqa: S324 - a name
    return f"{name[: MAX_NAME - 9]}_{digest}"


def perm_prefix(dbname: str) -> str:
    return f"{team_roles._base(dbname)}_p_"


def grantees(dbname: str, to) -> list[str]:
    if to == NOBODY:
        return []
    if to == EVERYONE:
        return [team_roles.member_role(dbname)]
    if isinstance(to, Role):
        return [role_group(dbname, r) for r in Role if r >= to]
    return [permission_group(dbname, to)]


class _Lookup:
    def __init__(self, function):
        self.function = function

    def __getitem__(self, key):
        return self.function(key)


def sql_names(dbname: str, schema: str) -> dict:
    """What `{…}` means in declared policies and functions."""

    def has(names):
        return (
            "("
            + " OR ".join(f"pg_has_role(current_user, {literal(n)}, 'USAGE')" for n in names)
            + ")"
        )

    return {
        "me": "orvel_gate.user_of(current_user)",
        "schema": q(schema),
        "member": q(team_roles.member_role(dbname)),
        "perm": _Lookup(lambda p: has([permission_group(dbname, p)])),
        "role": _Lookup(lambda r: has(grantees(dbname, Role[r.upper()]))),
    }


# --- SQL helpers -----------------------------------------------------------------------


class _DjangoConn:
    """psycopg's `conn.execute` on a Django connection."""

    def __init__(self, db=None):
        self.db = db or connection

    def execute(self, statement, params=None):
        cursor = self.db.cursor()
        cursor.execute(statement, params)
        return cursor


def _rows(conn, statement, params=None) -> list:
    return list(conn.execute(statement, params).fetchall())


def _exists(conn, role: str) -> bool:
    return bool(_rows(conn, "SELECT 1 FROM pg_roles WHERE rolname = %s", [role]))


def is_team_database(conn, dbname: str) -> bool:
    return _exists(conn, team_roles.member_role(dbname))


def _memberships(conn, role: str) -> set[str]:
    return {
        r[0]
        for r in _rows(
            conn,
            "SELECT g.rolname FROM pg_auth_members AS m "
            "JOIN pg_roles AS g ON g.oid = m.roleid JOIN pg_roles AS u ON u.oid = m.member "
            "WHERE u.rolname = %s",
            [role],
        )
    }


def _set_memberships(conn, role: str, wanted: set[str], managed: set[str]) -> None:
    """Make `role` a member of exactly `wanted` among the `managed` groups."""
    current = _memberships(conn, role) & managed
    for group in sorted(wanted - current):
        conn.execute(f"GRANT {q(group)} TO {q(role)}")
    for group in sorted(current - wanted):
        conn.execute(f"REVOKE {q(group)} FROM {q(role)}")


def _managed_groups(dbname: str) -> set[str]:
    return {
        team_roles.member_role(dbname),
        *(role_group(dbname, r) for r in Role),
        *(permission_group(dbname, p) for p in permission_names()),
    }


# --- whose groups ----------------------------------------------------------------------


def wanted_for(dbname: str, *, role_names, is_superuser: bool, permissions) -> set[str]:
    """The groups a person's login belongs to, from their Django groups and
    direct permissions."""
    known = permission_names()
    groups = {team_roles.member_role(dbname)}
    for name in role_names:
        role = Role.from_group_name(name)
        if role is not None:
            groups.add(role_group(dbname, role))
    if is_superuser:
        groups.add(role_group(dbname, Role.OWNER))
        permissions = known
    groups |= {permission_group(dbname, p) for p in permissions if p in known}
    return groups


def wanted_for_user(dbname: str, user) -> set[str]:
    """From the Django user, on Django's connection (it sees changes not yet
    committed, such as a role just assigned in the same transaction)."""
    from core.modules import PERMISSION_CONTENT_MODEL

    direct = user.user_permissions.filter(content_type__model=PERMISSION_CONTENT_MODEL).values_list(
        "content_type__app_label", "codename"
    )
    return wanted_for(
        dbname,
        role_names=list(user.groups.values_list("name", flat=True)),
        is_superuser=user.is_superuser,
        permissions={f"{label}.{codename}" for label, codename in direct},
    )


def _wanted_from_tables(conn, dbname: str, user_id) -> set[str]:
    from core.modules import PERMISSION_CONTENT_MODEL

    role_names = [
        r[0]
        for r in _rows(
            conn,
            "SELECT g.name FROM core_user_groups AS ug JOIN auth_group AS g ON g.id = ug.group_id "
            "WHERE ug.user_id = %s",
            [user_id],
        )
    ]
    superuser = _rows(conn, "SELECT is_superuser FROM core_user WHERE id = %s", [user_id])
    direct = _rows(
        conn,
        "SELECT ct.app_label || '.' || p.codename FROM core_user_user_permissions AS up "
        "JOIN auth_permission AS p ON p.id = up.permission_id "
        "JOIN django_content_type AS ct ON ct.id = p.content_type_id "
        "WHERE up.user_id = %s AND ct.model = %s",
        [user_id, PERMISSION_CONTENT_MODEL],
    )
    return wanted_for(
        dbname,
        role_names=role_names,
        is_superuser=bool(superuser and superuser[0][0]),
        permissions={r[0] for r in direct},
    )


def sync_login(conn, dbname: str, role: str, user_id) -> None:
    """One login's groups from the committed tables (core.team_roles.put_login)."""
    if is_team_database(conn, dbname):
        wanted = _wanted_from_tables(conn, dbname, str(user_id))
        _set_memberships(conn, role, wanted, _managed_groups(dbname))


def sync_person(admin, user) -> None:
    """After an Owner changed `user`'s role: their login's groups, through the
    admin connection. Nothing when they have no login yet."""
    dbname = admin.name
    role = team_roles.person_role(dbname, user.pk)
    wanted = wanted_for_user(dbname, user)
    with team_roles._connect(admin) as conn, conn.transaction():
        if _exists(conn, role) and is_team_database(conn, dbname):
            _set_memberships(conn, role, wanted, _managed_groups(dbname))


# --- applying everything ---------------------------------------------------------------


def _tables(conn, schema: str) -> set[str]:
    return {
        r[0]
        for r in _rows(
            conn,
            "SELECT c.relname FROM pg_class AS c JOIN pg_namespace AS n ON n.oid = c.relnamespace "
            "WHERE n.nspname = %s AND c.relkind IN ('r', 'p', 'v', 'm')",
            [schema],
        )
    }


def _table(label: str) -> str | None:
    if "." not in label:
        return label
    model = model_for(label)
    return model._meta.db_table if model is not None else None


def apply(conn=None, dbname: str | None = None) -> bool:
    """Make the database's grants, memberships and policies match the
    declarations. `conn` is a psycopg connection as the admin login (default:
    Django's connection). Returns False when this isn't a team database."""
    if conn is None:
        if connection.vendor != "postgresql":
            return False
        conn = _DjangoConn()
        dbname = dbname or connection.settings_dict["NAME"]
    if not is_team_database(conn, dbname):
        return False
    _apply(conn, dbname)
    return True


def _apply(conn, dbname: str) -> None:
    declarations = collect()
    schema = _rows(conn, "SELECT current_schema()")[0][0]
    member = team_roles.member_role(dbname)
    names = sql_names(dbname, schema)
    perms = sorted(permission_names())

    # Groups: one per role and per permission; drop permissions no manifest has now.
    groups = [role_group(dbname, r) for r in Role] + [permission_group(dbname, p) for p in perms]
    for group in groups:
        if not _exists(conn, group):
            conn.execute(f"CREATE ROLE {q(group)} NOLOGIN")
    for (stale,) in _rows(
        conn,
        "SELECT rolname FROM pg_roles WHERE starts_with(rolname, %s) AND NOT rolcanlogin",
        [perm_prefix(dbname)],
    ):
        if stale not in groups:
            conn.execute(f"DROP OWNED BY {q(stale)}")
            conn.execute(f"DROP ROLE {q(stale)}")

    # Start from nothing, so a privilege that's no longer declared goes away.
    everyone = ", ".join(q(r) for r in [member, *groups])
    conn.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA {q(schema)} FROM {everyone}")
    conn.execute(f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA {q(schema)} FROM {everyone}")
    conn.execute(
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA {q(schema)} REVOKE ALL ON TABLES FROM {q(member)}"
    )
    conn.execute(
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA {q(schema)} REVOKE ALL ON SEQUENCES FROM {q(member)}"
    )
    conn.execute(f"GRANT USAGE ON SCHEMA {q(schema)} TO {q(member)}")
    conn.execute(
        "GRANT EXECUTE ON FUNCTION orvel_gate.user_of(name), orvel_gate.password_of(uuid) "
        f"TO {q(member)}"
    )
    conn.execute(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {q(schema)} TO {q(member)}")

    existing = _tables(conn, schema)
    declared = set()
    for g in declarations.grants:
        tables = [t for t in map(_table, g.models) if t in existing]
        if g.to != NOBODY:
            declared.update(tables)
        to = grantees(dbname, g.to)
        if not tables or not to:
            continue
        if g.columns:
            columns = ", ".join(q(c) for c in g.columns)
            privileges = ", ".join(f"{p} ({columns})" for p in g.privileges)
        else:
            privileges = ", ".join(g.privileges)
        for table in tables:
            conn.execute(
                f"GRANT {privileges} ON {q(schema)}.{q(table)} TO {', '.join(q(r) for r in to)}"
            )
    # Owners back up everything, so they read every table someone may use.
    owner = q(role_group(dbname, Role.OWNER))
    for table in sorted(declared):
        conn.execute(f"GRANT SELECT ON {q(schema)}.{q(table)} TO {owner}")

    # Role groups have the permissions their Django groups have.
    by_group = {}
    for name, permission in _rows(
        conn,
        "SELECT g.name, ct.app_label || '.' || p.codename FROM auth_group_permissions AS gp "
        "JOIN auth_group AS g ON g.id = gp.group_id "
        "JOIN auth_permission AS p ON p.id = gp.permission_id "
        "JOIN django_content_type AS ct ON ct.id = p.content_type_id",
    ):
        by_group.setdefault(name, set()).add(permission)
    perm_groups = {permission_group(dbname, p) for p in perms}
    for role in Role:
        wanted = {
            permission_group(dbname, p) for p in by_group.get(role.group_name, ()) if p in perms
        }
        _set_memberships(conn, role_group(dbname, role), wanted, perm_groups)

    # Each person's login: their role and direct permissions.
    managed = _managed_groups(dbname)
    for login, user_id in _rows(
        conn,
        "SELECT l.role_name, l.user_id FROM orvel_gate.login AS l "
        "JOIN pg_roles AS r ON r.rolname = l.role_name WHERE l.user_id IS NOT NULL",
    ):
        _set_memberships(conn, login, _wanted_from_tables(conn, dbname, user_id), managed)

    for function in declarations.functions:
        conn.execute(function.format_map(names))

    # Row-level security: declared policies only.
    by_table = {}
    for p in declarations.policies:
        table = _table(p.model)
        if table in existing:
            by_table.setdefault(table, []).append(p)
    for table, policy in _rows(
        conn,
        "SELECT tablename, policyname FROM pg_policies "
        "WHERE schemaname = %s AND starts_with(policyname, %s)",
        [schema, POLICY_PREFIX],
    ):
        conn.execute(f"DROP POLICY {q(policy)} ON {q(schema)}.{q(table)}")
    for (table,) in _rows(
        conn,
        "SELECT c.relname FROM pg_class AS c JOIN pg_namespace AS n ON n.oid = c.relnamespace "
        "WHERE n.nspname = %s AND c.relrowsecurity",
        [schema],
    ):
        if table not in by_table and not _rows(
            conn,
            "SELECT 1 FROM pg_policies WHERE schemaname = %s AND tablename = %s",
            [schema, table],
        ):
            conn.execute(f"ALTER TABLE {q(schema)}.{q(table)} DISABLE ROW LEVEL SECURITY")
    for table, policies in by_table.items():
        conn.execute(f"ALTER TABLE {q(schema)}.{q(table)} ENABLE ROW LEVEL SECURITY")
        for p in policies:
            name = q(POLICY_PREFIX + p.name)
            statement = f"CREATE POLICY {name} ON {q(schema)}.{q(table)} FOR {p.command}"
            if p.using:
                statement += f" USING ({p.using.format_map(names)})"
            if p.check:
                statement += f" WITH CHECK ({p.check.format_map(names)})"
            conn.execute(statement)


def on_post_migrate(sender, **kwargs) -> None:
    """After `migrate` (once, on the last app's turn): grants for any new
    tables, when this is a team database and the connection may change them."""
    from django.apps import apps
    from django.db import connections

    if sender.label != list(apps.get_app_configs())[-1].label:
        return
    db = connections[kwargs.get("using") or "default"]
    if db.vendor != "postgresql":
        return
    conn = _DjangoConn(db)
    dbname = db.settings_dict["NAME"]
    if is_team_database(conn, dbname) and _can_apply(conn):
        _apply(conn, dbname)


def _can_apply(conn) -> bool:
    """Only the schema's owner (or a superuser) can change its grants."""
    row = _rows(
        conn,
        "SELECT r.rolsuper OR pg_has_role(current_user, n.nspowner, 'USAGE') "
        "FROM pg_roles AS r, pg_namespace AS n "
        "WHERE r.rolname = current_user AND n.nspname = current_schema()",
    )
    return bool(row and row[0][0])
