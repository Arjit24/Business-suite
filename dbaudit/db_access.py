"""Database access to the database's own change log (core.db_access).

Triggers write it through the SECURITY DEFINER function `dbaudit_log`, so no
person needs any privilege to add to it, and nobody may change or remove
entries (its own trigger refuses that even for the owner). Owners read it on
the Database changes page. The team sign-in tables it also logs
(`orvel_gate.login`, `.setting`) have no model and stay closed to everyone.
"""

from core.db_access import read
from core.roles import Role

grants = [read(Role.OWNER, "dbaudit.Change")]
