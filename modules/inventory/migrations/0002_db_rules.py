"""Postgres repeats the rules modules.inventory keeps (nothing on SQLite).

- Stock movements are insert-only: a mistake is fixed by another movement.
- Stock levels never go below zero (services refuse shortages). NOT VALID:
  only new writes are checked, so an old install with a stray negative level
  still migrates.

Violations raise IntegrityError in Django.
"""

from django.db import migrations

from dbaudit.operations import PostgresOnlySQL

MOVEMENT = """
CREATE FUNCTION inventory_movement_insert_only() RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION 'Stock movements can''t be changed or deleted.'
        USING ERRCODE = 'restrict_violation';
END
$$
"""

SQL = [
    MOVEMENT,
    "CREATE TRIGGER inventory_movement_insert_only BEFORE UPDATE OR DELETE "
    "ON inventory_stockmovement FOR EACH ROW EXECUTE FUNCTION inventory_movement_insert_only()",
    "ALTER TABLE inventory_stocklevel ADD CONSTRAINT inventory_stocklevel_not_negative "
    "CHECK (quantity >= 0) NOT VALID",
]

REVERSE = [
    "ALTER TABLE inventory_stocklevel DROP CONSTRAINT IF EXISTS inventory_stocklevel_not_negative",
    "DROP FUNCTION IF EXISTS inventory_movement_insert_only() CASCADE",
]


class Migration(migrations.Migration):
    dependencies = [
        ("inventory", "0001_initial"),
        ("dbaudit", "0001_initial"),
    ]

    operations = [PostgresOnlySQL(SQL, reverse_sql=REVERSE)]
