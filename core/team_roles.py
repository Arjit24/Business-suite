"""Team mode: the Postgres logins behind Orvel's users.

Every role here is named after the database, so two Orvel businesses on one
Postgres server (roles are server-wide) never share one:

- `<db>_gate`: logs in from every install; may only call
  `orvel_gate.login_info` and `orvel_gate.use_invite` (core.team_invites).
  It can read no tables.
- `<db>_member`: a group (no login) every person's login belongs to. For now
  it may read and write the app's tables, as the app itself could; step 7 of
  Phase 7 narrows this per role and module.
- `<db>_u_<id>`: one login per Orvel user, password derived from their Orvel
  password (core.team_login). Switching the user off sets NOLOGIN.

Creating and changing logins needs the Owner's admin connection (the
database owner, with CREATEROLE), unlocked by the Owner's password on their
own computer (core.team_admin). A person changing their own password does it
on their own login instead (`change_own_password`), as Postgres allows.

Passwords travel to the server inside ALTER/CREATE ROLE statements, over TLS:
Neon refuses pre-hashed (SCRAM) passwords, since it checks their strength.
"""

import logging
import re
import secrets

from core import team_login

log = logging.getLogger(__name__)

GATE_PASSWORD = "gate_password"  # noqa: S105 - a setting's name
GATE_ROLE = "gate_role"


class RoleError(Exception):
    """A login couldn't be created or changed; the message is safe to show."""


# --- names ----------------------------------------------------------------------


def _base(dbname: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_]", "_", dbname.lower()).strip("_") or "orvel"
    return cleaned[:40]


def gate_role(dbname: str) -> str:
    return f"{_base(dbname)}_gate"


def member_role(dbname: str) -> str:
    return f"{_base(dbname)}_member"


def person_role(dbname: str, user_pk) -> str:
    return f"{_base(dbname)}_u_{str(user_pk).replace('-', '')[:16]}"


# --- SQL helpers ---------------------------------------------------------------------


def _sql():
    from psycopg import sql

    return sql


def _role_exists(conn, name: str) -> bool:
    return conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [name]).fetchone() is not None


def _connect(admin):
    from core import team

    return team._connect(admin)


def grant_tables(conn, dbname: str) -> None:
    """Let the member group use every table and sequence of the app's schema,
    now and later (for tables the admin login creates in migrations)."""
    sql = _sql()
    member = sql.Identifier(member_role(dbname))
    schema = sql.Identifier(conn.execute("SELECT current_schema()").fetchone()[0])
    for statement in (
        "GRANT USAGE ON SCHEMA {schema} TO {member}",
        "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {schema} TO {member}",
        "GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA {schema} TO {member}",
        "ALTER DEFAULT PRIVILEGES IN SCHEMA {schema} "
        "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {member}",
        "ALTER DEFAULT PRIVILEGES IN SCHEMA {schema} "
        "GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO {member}",
    ):
        conn.execute(sql.SQL(statement).format(schema=schema, member=member))


def install(admin) -> tuple[str, str]:
    """Create (or refresh) the gate login and the member group in the team
    database, which must be migrated already. Returns the gate's
    (login, password) for team.json. Running it again gives the gate a new
    password, so only do that when every install will get the new one."""
    sql = _sql()
    dbname = admin.name
    gate, member = gate_role(dbname), member_role(dbname)
    password = secrets.token_urlsafe(32)
    with _connect(admin) as conn, conn.transaction():
        verb = "ALTER" if _role_exists(conn, gate) else "CREATE"
        conn.execute(
            sql.SQL(verb + " ROLE {} WITH LOGIN NOINHERIT PASSWORD {}").format(
                sql.Identifier(gate), sql.Literal(password)
            )
        )
        if not _role_exists(conn, member):
            conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(member)))
        for statement in (
            "GRANT USAGE ON SCHEMA orvel_gate TO {gate}, {member}",
            "GRANT EXECUTE ON FUNCTION orvel_gate.login_info(text) TO {gate}",
            "GRANT EXECUTE ON FUNCTION orvel_gate.use_invite(text, text) TO {gate}",
            "GRANT EXECUTE ON FUNCTION "
            "orvel_gate.change_own_login(text, integer, integer, integer) TO {member}",
        ):
            conn.execute(
                sql.SQL(statement).format(gate=sql.Identifier(gate), member=sql.Identifier(member))
            )
        grant_tables(conn, dbname)
        for key, value in ((GATE_ROLE, gate), (GATE_PASSWORD, password)):
            conn.execute(
                "INSERT INTO orvel_gate.setting (key, value) VALUES (%s, %s) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                [key, value],
            )
    return gate, password


def read_gate(admin) -> tuple[str, str]:
    """The gate's (login, password), for another computer joining the team."""
    with _connect(admin) as conn:
        rows = dict(conn.execute("SELECT key, value FROM orvel_gate.setting").fetchall())
    if GATE_ROLE not in rows or GATE_PASSWORD not in rows:
        raise RoleError("This team database has no gate login yet. Set up team mode again.")
    return rows[GATE_ROLE], rows[GATE_PASSWORD]


# --- people's logins ------------------------------------------------------------------


def put_login(admin, *, username: str, user_pk, password: str, active: bool = True) -> str:
    """Create the person's login, or give it a new password; record their salt.
    Returns the login name."""
    sql = _sql()
    dbname = admin.name
    role = person_role(dbname, user_pk)
    params = team_login.kdf_params()
    salt = team_login.new_salt()
    secret = team_login.derive(password, salt, **params)
    login = sql.SQL("LOGIN" if active else "NOLOGIN")
    with _connect(admin) as conn, conn.transaction():
        if _role_exists(conn, role):
            conn.execute(
                sql.SQL("ALTER ROLE {} WITH {} PASSWORD {}").format(
                    sql.Identifier(role), login, sql.Literal(secret)
                )
            )
        else:
            conn.execute(
                sql.SQL("CREATE ROLE {} WITH {} INHERIT PASSWORD {} IN ROLE {}").format(
                    sql.Identifier(role),
                    login,
                    sql.Literal(secret),
                    sql.Identifier(member_role(dbname)),
                )
            )
            _let_admin_end_sessions(conn, role)
        conn.execute(
            "DELETE FROM orvel_gate.login WHERE role_name = %s OR username = %s",
            [role, username.strip().lower()],
        )
        conn.execute(
            "INSERT INTO orvel_gate.login "
            "(username, role_name, salt, time_cost, memory_cost, parallelism) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            [
                username.strip().lower(),
                role,
                salt,
                params["time_cost"],
                params["memory_cost"],
                params["parallelism"],
            ],
        )
    return role


def _let_admin_end_sessions(conn, role: str) -> None:
    """Make the admin a member of the new login, so it may end its sessions
    (pg_terminate_backend) when the person is switched off. Best effort:
    providers that give the admin pg_signal_backend don't need it."""
    sql = _sql()
    try:
        with conn.transaction():
            conn.execute(sql.SQL("GRANT {} TO CURRENT_USER").format(sql.Identifier(role)))
    except Exception as error:  # noqa: BLE001 - optional
        log.info("Couldn't make the admin a member of %s: %s", role, error)


def switch_off(admin, user_pk) -> int:
    """No more sign-ins for this person, and end their open connections.
    Returns how many connections were ended."""
    sql = _sql()
    role = person_role(admin.name, user_pk)
    with _connect(admin) as conn:
        if not _role_exists(conn, role):
            return 0
        conn.execute(sql.SQL("ALTER ROLE {} WITH NOLOGIN").format(sql.Identifier(role)))
        ended = 0
        for (pid,) in conn.execute(
            "SELECT pid FROM pg_stat_activity WHERE usename = %s AND pid <> pg_backend_pid()",
            [role],
        ).fetchall():
            try:
                if conn.execute("SELECT pg_terminate_backend(%s)", [pid]).fetchone()[0]:
                    ended += 1
            except Exception as error:  # noqa: BLE001 - NOLOGIN already stops new ones
                log.warning("Couldn't end a connection of %s: %s", role, error)
        return ended


def switch_on(admin, user_pk) -> None:
    sql = _sql()
    role = person_role(admin.name, user_pk)
    with _connect(admin) as conn:
        if _role_exists(conn, role):
            conn.execute(sql.SQL("ALTER ROLE {} WITH LOGIN").format(sql.Identifier(role)))


def login_state(admin, user_pk) -> str | None:
    """'on', 'off', or None when the person has no login."""
    with _connect(admin) as conn:
        row = conn.execute(
            "SELECT rolcanlogin FROM pg_roles WHERE rolname = %s",
            [person_role(admin.name, user_pk)],
        ).fetchone()
    return None if row is None else ("on" if row[0] else "off")


def login_states(cursor, dbname: str, user_pks) -> dict:
    """{user pk: 'on' | 'off' | None} for many people in one query, on any
    connection (pg_roles is readable by every login; it never shows passwords)."""
    names = {person_role(dbname, pk): pk for pk in user_pks}
    states = dict.fromkeys(names.values())
    if names:
        cursor.execute(
            "SELECT rolname, rolcanlogin FROM pg_roles WHERE rolname = ANY(%s)", [list(names)]
        )
        for name, can_login in cursor.fetchall():
            states[names[name]] = "on" if can_login else "off"
    return states


def change_own_password(cursor, password: str) -> str:
    """On the person's own connection (a Django cursor, inside the transaction
    that saves their new Orvel password): give their login the password
    derived from `password` and record the new salt. Returns the new secret."""
    sql = _sql()
    params = team_login.kdf_params()
    salt = team_login.new_salt()
    secret = team_login.derive(password, salt, **params)
    statement = sql.SQL("ALTER ROLE CURRENT_USER WITH PASSWORD {}").format(sql.Literal(secret))
    cursor.execute(statement.as_string(cursor.connection))
    cursor.execute(
        "SELECT orvel_gate.change_own_login(%s, %s, %s, %s)",
        [salt, params["time_cost"], params["memory_cost"], params["parallelism"]],
    )
    if cursor.fetchone()[0] != 1:
        raise RoleError("Your database login wasn't found. Ask the Owner to reset your password.")
    return secret


def drop_login(admin, user_pk) -> None:
    """Remove a login entirely (tests, and a person deleted for good)."""
    sql = _sql()
    role = person_role(admin.name, user_pk)
    with _connect(admin) as conn, conn.transaction():
        conn.execute("DELETE FROM orvel_gate.login WHERE role_name = %s", [role])
        if _role_exists(conn, role):
            conn.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
            conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))
