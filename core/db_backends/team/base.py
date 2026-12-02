"""Django's Postgres backend, connecting as whoever the request belongs to.

The settings hold only the gate login. For each request core.team_login says
whose login to use (the signed-in person, or an admin/background override);
a connection kept open from a request by someone else is closed and a new one
opened as the right person, so one person's request never runs on another's
connection. Outside team mode this backend isn't used.
"""

from django.db.backends.postgresql import base

from core import team_login


class DatabaseWrapper(base.DatabaseWrapper):
    connected_as = None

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
