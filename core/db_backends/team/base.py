"""Django's Postgres backend, connecting as whoever the request belongs to.

The settings hold only the gate login. For each request core.team_login says
whose login to use (the signed-in person, or an admin/background override);
a connection kept open from a request by someone else is closed and a new one
opened as the right person, so one person's request never runs on another's
connection. Outside team mode this backend isn't used.
"""

from django.db.backends.postgresql import base, operations

from core import team_login


class DatabaseOperations(operations.DatabaseOperations):
    compiler_module = "core.db_backends.team.compiler"


class DatabaseWrapper(base.DatabaseWrapper):
    ops_class = DatabaseOperations
    connected_as = None
    # Tests acting as a person with SET ROLE set this to True.
    person_override = None
    _hides_secrets = None

    @property
    def as_person(self) -> bool:
        """Connected as someone's own login (or the admin's), not the gate's."""
        if self.person_override is not None:
            return self.person_override
        return team_login.credentials() is not None

    def hides_secrets(self) -> bool:
        """True when this login may not read secret columns directly, so the
        compiler reads them through their functions (core.db_backends.team.compiler).
        Asked once per connection."""
        if not self.as_person:
            return False
        if self.person_override:
            return True
        self.ensure_connection()
        if self._hides_secrets is None:
            with self.connection.cursor() as cursor:
                cursor.execute(
                    "SELECT to_regclass('core_user') IS NOT NULL "
                    "AND NOT has_column_privilege('core_user', 'password', 'SELECT')"
                )
                self._hides_secrets = bool(cursor.fetchone()[0])
        return self._hides_secrets

    def _wanted(self) -> tuple[str, str]:
        found = team_login.credentials()
        if found is None:
            return self.settings_dict.get("USER") or "", self.settings_dict.get("PASSWORD") or ""
        return found

    def get_connection_params(self):
        params = super().get_connection_params()
        params["user"], params["password"] = self._wanted()
        return params

    def get_new_connection(self, conn_params):
        connection = super().get_new_connection(conn_params)
        self.connected_as = conn_params.get("user")
        self._hides_secrets = None
        return connection

    def ensure_connection(self):
        if self.connection is not None and self.connected_as != self._wanted()[0]:
            if self.in_atomic_block:
                raise RuntimeError(
                    "Can't switch database logins inside a transaction "
                    f"(connected as {self.connected_as})."
                )
            self.close()
        super().ensure_connection()
