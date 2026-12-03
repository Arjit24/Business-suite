"""The database's own rules and change log (team mode, Postgres only).

In team mode staff could reach the shared Postgres database directly, so the
business rules the app checks are repeated as Postgres triggers and
constraints (in each module's migrations, using `PostgresOnlySQL`), and a
trigger on every Orvel table records each row change, with the database login
that made it, in `dbaudit_change`. Nobody can change or delete that log.

On SQLite (single-computer installs) all of this is skipped.
"""
