"""Team mode sign-in (Phase 7 step 6): the `orvel_gate` schema.

Postgres only; nothing happens on SQLite. The schema holds, per person, the
salt and Argon2id settings that turn their Orvel password into the password
of their own Postgres login (core.team_login). Nobody but the schema owner
can read its tables: the gate login reads one person's row through
`login_info`, and people change their own row through `change_own_login`.
core.team_roles grants EXECUTE on those functions to the right roles.
"""

from django.db import migrations

FORWARD = """
CREATE SCHEMA IF NOT EXISTS orvel_gate;
REVOKE ALL ON SCHEMA orvel_gate FROM PUBLIC;

CREATE TABLE IF NOT EXISTS orvel_gate.login (
    username text PRIMARY KEY CHECK (username = lower(username)),
    role_name text NOT NULL UNIQUE,
    salt text NOT NULL,
    time_cost integer NOT NULL,
    memory_cost integer NOT NULL,
    parallelism integer NOT NULL,
    changed_at timestamptz NOT NULL DEFAULT now()
);
REVOKE ALL ON orvel_gate.login FROM PUBLIC;

-- The gate login's own password, so another computer can join the team
-- (read with the Owner's admin connection only).
CREATE TABLE IF NOT EXISTS orvel_gate.setting (
    key text PRIMARY KEY,
    value text NOT NULL
);
REVOKE ALL ON orvel_gate.setting FROM PUBLIC;

CREATE OR REPLACE FUNCTION orvel_gate.login_info(p_username text)
RETURNS TABLE (role_name text, salt text, time_cost integer, memory_cost integer,
               parallelism integer)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
    SELECT l.role_name, l.salt, l.time_cost, l.memory_cost, l.parallelism
    FROM orvel_gate.login AS l
    WHERE l.username = lower(p_username)
$$;
REVOKE ALL ON FUNCTION orvel_gate.login_info(text) FROM PUBLIC;

-- A person changing their own password (ALTER ROLE CURRENT_USER … in the same
-- transaction) records their new salt here. session_user is the person's
-- login even inside this SECURITY DEFINER function.
CREATE OR REPLACE FUNCTION orvel_gate.change_own_login(
    p_salt text, p_time_cost integer, p_memory_cost integer, p_parallelism integer)
RETURNS integer
LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    changed integer;
BEGIN
    UPDATE orvel_gate.login
    SET salt = p_salt, time_cost = p_time_cost, memory_cost = p_memory_cost,
        parallelism = p_parallelism, changed_at = now()
    WHERE role_name = session_user;
    GET DIAGNOSTICS changed = ROW_COUNT;
    RETURN changed;
END
$$;
REVOKE ALL ON FUNCTION orvel_gate.change_own_login(text, integer, integer, integer) FROM PUBLIC;
"""

BACKWARD = "DROP SCHEMA IF EXISTS orvel_gate CASCADE;"


def forward(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(FORWARD)


def backward(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(BACKWARD)


class Migration(migrations.Migration):
    dependencies = [("core", "0009_job_runs")]

    operations = [migrations.RunPython(forward, backward)]
