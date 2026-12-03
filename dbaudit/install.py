"""Put the change-log trigger on every Orvel table (Postgres only).

Runs after every `migrate` (post_migrate, see apps.py), so a table added by a
new migration gets the trigger the same day. The `dbaudit.E001` database
check and the tests report any table still without it.
"""

from django.apps import apps
from django.conf import settings
from django.db import connections

TRIGGER = "dbaudit_log"
LOG_TABLE = "dbaudit_change"

# Orvel tables Django has no model for, made by RunSQL in their own schema:
# team-mode sign-in (core 0010_team_gate). Logged as "schema.table", with
# column names only, never values (the gate's setting holds a password).
SQL_TABLES = {"orvel_gate.login": "username", "orvel_gate.setting": "key"}


def _is_orvel_app(config) -> bool:
    base = settings.BASE_DIR
    path = base / config.path
    return path.is_relative_to(base) and ".venv" not in path.parts and config.label != "dbaudit"


def orvel_tables() -> dict[str, str]:
    """{table: primary-key column} for every table of this repo's apps,
    including many-to-many tables (a user's roles)."""
    found = {}
    for config in apps.get_app_configs():
        if not _is_orvel_app(config):
            continue
        for model in config.get_models(include_auto_created=True):
            meta = model._meta
            if meta.managed and not meta.proxy and not meta.swapped:
                found[meta.db_table] = meta.pk.column
    return {**found, **SQL_TABLES}


def _quoted(connection, table: str) -> str:
    return ".".join(connection.ops.quote_name(part) for part in table.split("."))


def is_ready(connection) -> bool:
    """Postgres, with this app's migration applied."""
    if connection.vendor != "postgresql":
        return False
    with connection.cursor() as cursor:
        cursor.execute("SELECT to_regclass(%s) IS NOT NULL", [LOG_TABLE])
        return cursor.fetchone()[0]


def missing(using="default") -> list[str]:
    """Orvel tables that exist but have no change-log trigger."""
    connection = connections[using]
    if not is_ready(connection):
        return []
    tables = orvel_tables()
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT name FROM unnest(%s::text[]) AS name WHERE to_regclass(name) IS NOT NULL",
            [[_quoted(connection, t) for t in tables]],
        )
        existing = {row[0] for row in cursor.fetchall()}
        cursor.execute(
            "SELECT CASE WHEN c.relnamespace = current_schema()::regnamespace THEN c.relname "
            "ELSE n.nspname || '.' || c.relname END "
            "FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE t.tgname = %s",
            [TRIGGER],
        )
        have = {row[0] for row in cursor.fetchall()}
    return sorted(t for t in tables if _quoted(connection, t) in existing and t not in have)


def install(using="default") -> list[str]:
    """Add the trigger where it's missing. Returns the tables changed."""
    connection = connections[using]
    tables = missing(using)
    if not tables:
        return []
    pk_columns = orvel_tables()
    with connection.cursor() as cursor:
        for table in tables:
            pk = pk_columns[table].replace("'", "''")
            target = _quoted(connection, table)
            cursor.execute(
                f"CREATE TRIGGER {TRIGGER} AFTER INSERT OR UPDATE OR DELETE ON {target} "
                f"FOR EACH ROW EXECUTE FUNCTION dbaudit_log('{pk}')"
            )
    return tables
