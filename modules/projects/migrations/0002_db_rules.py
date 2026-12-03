"""Postgres repeats the rule modules.projects keeps (nothing on SQLite):
time on an invoice is locked. It can't be changed or deleted; the only
change allowed is losing its task when the task is deleted (the foreign key
is SET_NULL, and the app lets tasks be deleted).

Violations raise IntegrityError in Django.
"""

from django.db import migrations

from dbaudit.operations import PostgresOnlySQL

TIME_ENTRY = """
CREATE FUNCTION projects_timeentry_rules() RETURNS trigger
LANGUAGE plpgsql
SET search_path = __SCHEMA__, pg_catalog, pg_temp
AS $$
BEGIN
    IF orvel_rules_relaxed(TG_RELID) OR OLD.invoice_id IS NULL THEN
        RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
    END IF;
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'This time is on an invoice, so it can''t be deleted.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.task_id IS NULL
       AND orvel_changed_columns(to_jsonb(OLD), to_jsonb(NEW)) <@ ARRAY['task_id', 'updated_at'] THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'This time is on an invoice, so it can''t be changed.'
        USING ERRCODE = 'restrict_violation';
END
$$
"""

SQL = [
    TIME_ENTRY,
    "CREATE TRIGGER projects_timeentry_rules BEFORE UPDATE OR DELETE ON projects_timeentry "
    "FOR EACH ROW EXECUTE FUNCTION projects_timeentry_rules()",
]

REVERSE = ["DROP FUNCTION IF EXISTS projects_timeentry_rules() CASCADE"]


class Migration(migrations.Migration):
    dependencies = [
        ("projects", "0001_initial"),
        ("dbaudit", "0001_initial"),
    ]

    operations = [PostgresOnlySQL(SQL, reverse_sql=REVERSE)]
