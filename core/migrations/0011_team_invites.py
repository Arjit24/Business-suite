"""Team mode invites (Phase 7 step 9).

`TeamInvite` keeps a hash of each one-time invite code. On Postgres,
`orvel_gate.use_invite` lets a new install's gate login (which can read no
tables) use a code once: it checks the hash, the expiry and that it wasn't
used, marks it used, writes the audit entry, and returns the business name
for the sign-in page. Nothing happens on SQLite.
"""

import uuid

from django.db import migrations, models

import core.models

FUNCTION = """
CREATE OR REPLACE FUNCTION orvel_gate.use_invite(p_hash text, p_computer text)
RETURNS TABLE (status text, business text)
LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    found record;
    computer text := left(coalesce(p_computer, ''), 100);
BEGIN
    business := '';
    SELECT i.id, i.expires_at, i.used_at INTO found
    FROM {schema}.core_teaminvite AS i
    WHERE i.code_hash = p_hash
    FOR UPDATE;
    IF NOT FOUND THEN
        status := 'unknown';
        RETURN NEXT;
        RETURN;
    END IF;
    IF found.used_at IS NOT NULL THEN
        status := 'used';
    ELSIF found.expires_at <= now() THEN
        status := 'expired';
    ELSE
        status := 'ok';
        UPDATE {schema}.core_teaminvite
        SET used_at = now(), used_on = computer, updated_at = now()
        WHERE id = found.id;
        SELECT coalesce(max(b.name), '') INTO business FROM {schema}.core_businessprofile AS b;
    END IF;
    -- Every try with a real code goes in the app's audit log: a refused one
    -- may mean the code was passed on.
    INSERT INTO {schema}.core_auditentry
        (id, created_at, updated_at, actor_id, actor_label, action, object_type,
         object_id, object_label, changes, ip_address)
    VALUES (
        gen_random_uuid(), now(), now(), NULL, '', 'update', 'core.teaminvite',
        found.id::text,
        CASE status
            WHEN 'ok' THEN 'Team invite used to join a computer'
            ELSE 'Team invite refused (' || status || ')'
        END,
        jsonb_build_object('used_on', jsonb_build_array(NULL, computer),
                           'result', jsonb_build_array(NULL, status)),
        NULL);
    RETURN NEXT;
END
$$;
REVOKE ALL ON FUNCTION orvel_gate.use_invite(text, text) FROM PUBLIC;

-- A team database made before this version: let its gate login use invites.
DO $$
DECLARE
    gate text;
BEGIN
    SELECT value INTO gate FROM orvel_gate.setting WHERE key = 'gate_role';
    IF gate IS NOT NULL AND EXISTS (SELECT 1 FROM pg_roles WHERE rolname = gate) THEN
        EXECUTE format('GRANT EXECUTE ON FUNCTION orvel_gate.use_invite(text, text) TO %I', gate);
    END IF;
END
$$;
"""

BACKWARD = "DROP FUNCTION IF EXISTS orvel_gate.use_invite(text, text);"


def forward(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT current_schema()")
        schema = cursor.fetchone()[0]
        # No parameters: the SQL has its own % signs (format('… %I', …)).
        cursor.execute(FUNCTION.replace("{schema}", schema_editor.quote_name(schema)))


def backward(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(BACKWARD)


class Migration(migrations.Migration):
    dependencies = [("core", "0010_team_gate")]

    operations = [
        migrations.CreateModel(
            name="TeamInvite",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4, editable=False, primary_key=True, serialize=False
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("code_hash", models.CharField(max_length=64, unique=True)),
                ("expires_at", models.DateTimeField()),
                ("used_at", models.DateTimeField(blank=True, null=True)),
                ("used_on", models.CharField(blank=True, max_length=100)),
                ("created_by_id", models.UUIDField(blank=True, null=True)),
                ("created_by_label", models.CharField(blank=True, max_length=150)),
            ],
            options={"ordering": ["-created_at"]},
            bases=(core.models.Audited, models.Model),
        ),
        migrations.RunPython(forward, backward),
    ]
