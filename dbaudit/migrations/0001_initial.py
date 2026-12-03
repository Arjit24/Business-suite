"""The change log table, its trigger function, and two helpers the business
rules in other apps' migrations use. Postgres only; nothing on SQLite.

- orvel_changed_columns(old, new): names of the columns that differ.
- orvel_rules_relaxed(table): true only while a backup is being restored
  (`SET LOCAL orvel.restoring = 'on'`, core.backup) by a login that owns the
  table. The owner can switch triggers off anyway, so this gives nobody a new
  right; it lets restore load issued invoices with their lines.
- dbaudit_log(): writes a row to dbaudit_change. SECURITY DEFINER, so staff
  logins need (and get) no rights on the log table.
"""

import uuid

from django.db import migrations, models

from dbaudit.operations import PostgresOnlySQL

TABLE = """
CREATE TABLE dbaudit_change (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    table_name varchar(127) NOT NULL,
    row_id varchar(64) NOT NULL DEFAULT '',
    action varchar(6) NOT NULL CHECK (action IN ('insert', 'update', 'delete')),
    changed_columns jsonb NOT NULL DEFAULT '[]'::jsonb,
    db_user varchar(63) NOT NULL DEFAULT session_user,
    transaction_id bigint NOT NULL DEFAULT txid_current()
)
"""

INDEXES = [
    "CREATE INDEX dbaudit_change_created_idx ON dbaudit_change (created_at DESC)",
    "CREATE INDEX dbaudit_change_tx_idx ON dbaudit_change (transaction_id)",
    "CREATE INDEX dbaudit_change_row_idx ON dbaudit_change (table_name, row_id)",
    "REVOKE ALL ON dbaudit_change FROM PUBLIC",
]

CHANGED_COLUMNS = """
CREATE FUNCTION orvel_changed_columns(old_row jsonb, new_row jsonb) RETURNS text[]
LANGUAGE sql IMMUTABLE
SET search_path = pg_catalog, pg_temp
AS $$
    SELECT coalesce(array_agg(n.key ORDER BY n.key), '{}')
    FROM jsonb_each(new_row) AS n JOIN jsonb_each(old_row) AS o USING (key)
    WHERE n.value IS DISTINCT FROM o.value
$$
"""

RULES_RELAXED = """
CREATE FUNCTION orvel_rules_relaxed(relid oid) RETURNS boolean
LANGUAGE sql STABLE
SET search_path = pg_catalog, pg_temp
AS $$
    SELECT coalesce(current_setting('orvel.restoring', true), '') = 'on'
       AND pg_has_role(current_user, (SELECT relowner FROM pg_class WHERE oid = relid), 'MEMBER')
$$
"""

LOG = """
CREATE FUNCTION dbaudit_log() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = __SCHEMA__, pg_catalog, pg_temp
AS $$
DECLARE
    rid text;
    cols text[] := '{}';
BEGIN
    IF TG_OP = 'DELETE' THEN
        EXECUTE format('SELECT ($1).%I::text', TG_ARGV[0]) INTO rid USING OLD;
    ELSE
        EXECUTE format('SELECT ($1).%I::text', TG_ARGV[0]) INTO rid USING NEW;
    END IF;
    IF TG_OP = 'UPDATE' THEN
        cols := orvel_changed_columns(to_jsonb(OLD), to_jsonb(NEW));
        IF cardinality(cols) = 0 THEN
            RETURN NULL;  -- saved without changing anything
        END IF;
    END IF;
    INSERT INTO dbaudit_change (table_name, row_id, action, changed_columns, db_user)
    VALUES (
        CASE WHEN TG_TABLE_SCHEMA = current_schema() THEN TG_TABLE_NAME
             ELSE TG_TABLE_SCHEMA || '.' || TG_TABLE_NAME END,
        coalesce(rid, ''), lower(TG_OP), to_jsonb(cols), session_user
    );
    RETURN NULL;
END
$$
"""

INSERT_ONLY = """
CREATE FUNCTION dbaudit_insert_only() RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION 'The database change log can''t be changed or deleted.'
        USING ERRCODE = 'restrict_violation';
END
$$
"""

INSERT_ONLY_TRIGGERS = [
    "CREATE TRIGGER dbaudit_change_insert_only BEFORE UPDATE OR DELETE ON dbaudit_change "
    "FOR EACH ROW EXECUTE FUNCTION dbaudit_insert_only()",
    "CREATE TRIGGER dbaudit_change_no_truncate BEFORE TRUNCATE ON dbaudit_change "
    "FOR EACH STATEMENT EXECUTE FUNCTION dbaudit_insert_only()",
]

REVERSE = [
    "DROP TABLE IF EXISTS dbaudit_change",
    "DROP FUNCTION IF EXISTS dbaudit_insert_only()",
    # Removing the function removes the trigger on every table with it.
    "DROP FUNCTION IF EXISTS dbaudit_log() CASCADE",
    "DROP FUNCTION IF EXISTS orvel_rules_relaxed(oid)",
    "DROP FUNCTION IF EXISTS orvel_changed_columns(jsonb, jsonb)",
]


class Migration(migrations.Migration):
    initial = True

    dependencies = []

    operations = [
        migrations.CreateModel(
            name="Change",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4, editable=False, primary_key=True, serialize=False
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("table_name", models.CharField(max_length=127)),
                ("row_id", models.CharField(blank=True, max_length=64)),
                (
                    "action",
                    models.CharField(
                        choices=[("insert", "Added"), ("update", "Changed"), ("delete", "Deleted")],
                        max_length=6,
                    ),
                ),
                ("changed_columns", models.JSONField(default=list)),
                ("db_user", models.CharField(max_length=63)),
                ("transaction_id", models.BigIntegerField(db_index=True)),
            ],
            options={
                "db_table": "dbaudit_change",
                "ordering": ["-created_at"],
                "managed": False,
            },
        ),
        PostgresOnlySQL(
            [
                TABLE,
                *INDEXES,
                CHANGED_COLUMNS,
                RULES_RELAXED,
                LOG,
                INSERT_ONLY,
                *INSERT_ONLY_TRIGGERS,
            ],
            reverse_sql=REVERSE,
        ),
    ]
