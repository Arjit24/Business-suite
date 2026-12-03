"""Database access to People (core.db_access).

Everyone with `view_directory` reads the directory (every employee's work
details). Private details are encrypted (modules.people.hr), and the rows that
hold them are still limited: a private record and documents are readable by
the person and by `manage_people` only (row-level security), and the
details waiting to be encrypted after the update (`waiting_notes`) by
`manage_people` only. Sealed keys are readable by the person they're sealed
to; `manage_people` holders (Owners included) write them all, since they
share the HR key and record keys with others.

The functions here are also what Leave's policies use to tell whose record
is whose: `people_employee_of(user id)` and `people_reports_of(user id)`.
"""

from core.db_access import Policy, read, write

EMPLOYEE = "people.Employee"
DOCUMENT = "people.Document"
RECORD = "people.PrivateRecord"
SEAL = "people.Seal"
RECORD_COLUMNS = (  # all but waiting_notes
    "id",
    "created_at",
    "updated_at",
    "employee_id",
    "record_key",
    "details",
    "notes",
    "waiting",
)


def reading_directory(to):
    """Names, jobs and who reports to whom: no private details."""
    return [read(to, "people.Department", EMPLOYEE)]


grants = [
    *reading_directory("people.view_directory"),
    read("people.view_directory", DOCUMENT, SEAL, "people.HRKey"),  # own rows (below)
    read("people.view_directory", RECORD, columns=RECORD_COLUMNS),
    write(
        "people.manage_people",
        "people.Department",
        EMPLOYEE,
        DOCUMENT,
        RECORD,
        SEAL,
        "people.HRKey",
    ),
]

MANAGES = "{perm[people.manage_people]} OR {role[owner]}"
OWN_EMPLOYEE = "employee_id = {schema}.people_employee_of({me})"
OWN_KEY = "user_key_id IN (SELECT k.id FROM {schema}.core_userkey AS k WHERE k.user_id = {me})"

policies = [
    Policy(DOCUMENT, "own_or_manager", "SELECT", using=f"{OWN_EMPLOYEE} OR {MANAGES}"),
    Policy(DOCUMENT, "manager", "ALL", using=MANAGES),
    Policy(RECORD, "own_or_manager", "SELECT", using=f"{OWN_EMPLOYEE} OR {MANAGES}"),
    Policy(RECORD, "manager", "ALL", using=MANAGES),
    Policy(SEAL, "own_or_manager", "SELECT", using=f"{OWN_KEY} OR {MANAGES}"),
    Policy(SEAL, "manager", "ALL", using=MANAGES),
]

functions = [
    """
CREATE OR REPLACE FUNCTION {schema}.people_employee_of(p_user uuid)
RETURNS uuid LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$ SELECT e.id FROM {schema}.people_employee AS e WHERE e.user_id = p_user $$;
REVOKE ALL ON FUNCTION {schema}.people_employee_of(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION {schema}.people_employee_of(uuid) TO {member};

CREATE OR REPLACE FUNCTION {schema}.people_reports_of(p_user uuid)
RETURNS SETOF uuid LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
    SELECT e.id FROM {schema}.people_employee AS e
    JOIN {schema}.people_employee AS boss ON boss.id = e.manager_id
    WHERE boss.user_id = p_user
$$;
REVOKE ALL ON FUNCTION {schema}.people_reports_of(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION {schema}.people_reports_of(uuid) TO {member};
DROP FUNCTION IF EXISTS {schema}.people_private(uuid);
""",
]
