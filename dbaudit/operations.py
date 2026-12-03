"""Migration operations for SQL that only Postgres runs."""

from django.db import migrations

SCHEMA = "__SCHEMA__"


class PostgresOnlySQL(migrations.RunSQL):
    """`RunSQL` that does nothing on other databases (SQLite installs).

    `__SCHEMA__` in the SQL becomes the quoted current schema, so functions
    can pin their `search_path` (`SET search_path = __SCHEMA__, pg_catalog,
    pg_temp`): a login can't then put its own table or function in front of
    ours, for instance a temporary table with the same name.
    """

    def _run(self, schema_editor, sqls):
        connection = schema_editor.connection
        if connection.vendor != "postgresql":
            return
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_schema()")
            schema = connection.ops.quote_name(cursor.fetchone()[0])
        self._run_sql(schema_editor, [sql.replace(SCHEMA, schema) for sql in sqls])

    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        if self.allow_migrate_model_for(app_label, schema_editor):
            self._run(schema_editor, self._list(self.sql))

    def database_backwards(self, app_label, schema_editor, from_state, to_state):
        if self.reverse_sql is None:
            raise NotImplementedError("You cannot reverse this operation")
        if self.allow_migrate_model_for(app_label, schema_editor):
            self._run(schema_editor, self._list(self.reverse_sql))

    def allow_migrate_model_for(self, app_label, schema_editor):
        from django.db import router

        return router.allow_migrate(schema_editor.connection.alias, app_label, **(self.hints or {}))

    @staticmethod
    def _list(sql):
        return [sql] if isinstance(sql, str) else list(sql)

    def describe(self):
        return "Postgres-only SQL"
