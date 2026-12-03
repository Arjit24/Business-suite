"""Team mode database grants (Phase 7 step 7): who is asking, and passwords.

Postgres only; nothing happens on SQLite.

- `orvel_gate.login.user_id`: the Orvel user behind each person's login, so
  row-level security can tell whose rows are whose.
- `orvel_gate.user_of(role)`: that user id for a login name. Policies call it
  with `current_user`, the login running the query (it can't be read inside a
  SECURITY DEFINER function, hence the argument). It tells nobody anything
  secret: user ids are readable in `core_user` anyway.
- `orvel_gate.password_of(user id)`: the password hash, for the person's own
  login or a login that may read the column (Owners). Everyone else gets NULL.
  In team mode the database backend reads `core_user.password` through it
  (core.db_backends.team), so lists of people work while the column itself
  stays unreadable to Staff and Managers.
"""

from django.db import migrations

FORWARD = """
ALTER TABLE orvel_gate.login ADD COLUMN IF NOT EXISTS user_id uuid;
UPDATE orvel_gate.login AS l SET user_id = u.id
FROM core_user AS u WHERE l.user_id IS NULL AND lower(u.username) = l.username;

CREATE OR REPLACE FUNCTION orvel_gate.user_of(p_role name)
RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
    SELECT l.user_id FROM orvel_gate.login AS l WHERE l.role_name = p_role
$$;
REVOKE ALL ON FUNCTION orvel_gate.user_of(name) FROM PUBLIC;

CREATE OR REPLACE FUNCTION orvel_gate.password_of(p_user uuid)
RETURNS varchar
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
    SELECT u.password FROM public.core_user AS u
    WHERE u.id = p_user
      AND (has_column_privilege(session_user, 'public.core_user', 'password', 'SELECT')
           OR EXISTS (SELECT 1 FROM orvel_gate.login AS l
                      WHERE l.user_id = u.id
                        AND pg_has_role(session_user, l.role_name, 'MEMBER')))
$$;
REVOKE ALL ON FUNCTION orvel_gate.password_of(uuid) FROM PUBLIC;
"""

BACKWARD = """
DROP FUNCTION IF EXISTS orvel_gate.password_of(uuid);
DROP FUNCTION IF EXISTS orvel_gate.user_of(name);
ALTER TABLE orvel_gate.login DROP COLUMN IF EXISTS user_id;
"""


def forward(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(FORWARD)


def backward(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(BACKWARD)


class Migration(migrations.Migration):
    dependencies = [("core", "0010_team_gate")]

    operations = [migrations.RunPython(forward, backward)]
