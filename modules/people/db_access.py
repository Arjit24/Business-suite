"""Database access to People (core.db_access).

Everyone with `view_directory` reads the directory's columns of every
employee; the private ones (`PRIVATE_COLUMNS`) only `manage_people` reads
directly. A person reads their own through `people_private(employee id)`, a
function that answers for their own record only (people.services uses it in
team mode). Documents are rows of their own: the person's, or everyone's
for `manage_people`.

The functions here are also what Leave's policies use to tell whose record
is whose: `people_employee_of(user id)` and `people_reports_of(user id)`.
"""

from core.db_access import Policy, read, write
from modules.people.models import PRIVATE_FIELDS

EMPLOYEE = "people.Employee"
DOCUMENT = "people.Document"
PRIVATE_COLUMNS = PRIVATE_FIELDS
PUBLIC_COLUMNS = (
    "id",
    "created_at",
    "updated_at",
    "name",
    "job_title",
    "department_id",
    "manager_id",
    "work_email",
    "work_phone",
    "user_id",
    "employment",
    "starts_on",
    "ends_on",
)


def reading_directory(to):
    """Names, jobs and who reports to whom: no private details."""
    return [read(to, "people.Department"), read(to, EMPLOYEE, columns=PUBLIC_COLUMNS)]


grants = [
    *reading_directory("people.view_directory"),
    read("people.view_directory", DOCUMENT),  # their own documents only (policy below)
    write("people.manage_people", "people.Department", EMPLOYEE, DOCUMENT),
]

MANAGES = "{perm[people.manage_people]} OR {role[owner]}"

policies = [
    Policy(
        DOCUMENT,
        "own_or_manager",
        "SELECT",
        using=f"employee_id = {{schema}}.people_employee_of({{me}}) OR {MANAGES}",
    ),
    Policy(DOCUMENT, "manager", "ALL", using=MANAGES),
]

_PRIVATE_TYPES = ", ".join(
    f"{c} date" if c == "birthday" else f"{c} text" for c in PRIVATE_COLUMNS if c != "notes"
)
_PRIVATE_SELECT = ", ".join(
    f"e.{c}" if c == "birthday" else f"e.{c}::text" for c in PRIVATE_COLUMNS if c != "notes"
)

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
""",
    f"""
DROP FUNCTION IF EXISTS {{schema}}.people_private(uuid);
CREATE FUNCTION {{schema}}.people_private(p_employee uuid)
RETURNS TABLE ({_PRIVATE_TYPES})
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
    SELECT {_PRIVATE_SELECT} FROM {{schema}}.people_employee AS e
    JOIN orvel_gate.login AS l ON l.user_id = e.user_id
    WHERE e.id = p_employee AND pg_has_role(session_user, l.role_name, 'MEMBER')
$$;
REVOKE ALL ON FUNCTION {{schema}}.people_private(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION {{schema}}.people_private(uuid) TO {{member}};
""",  # noqa: S608 - column names from PRIVATE_FIELDS
]
