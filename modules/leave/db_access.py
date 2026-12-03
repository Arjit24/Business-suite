"""Database access to Leave (core.db_access).

Requests are personal (the kind of leave can be private): a person reads
their own, someone's manager in People reads their team's, and
`approve_leave` reads everyone's. Who's off (dates only) comes from the
TimeAway view, which everyone with `request_leave` or the directory reads.
A person may only ask for leave for themselves (pending, unless the kind
needs no approval) and cancel their own; managers and approvers decide.
The `people_employee_of` and `people_reports_of` functions are People's.
"""

from core.db_access import Policy, grant, read, write
from modules.people.db_access import reading_directory

REQUEST = "leave.LeaveRequest"
SETTINGS = ("leave.LeaveType", "leave.Holiday", "leave.LeaveSettings")
DECISION_COLUMNS = ("status", "decided_by_id", "decided_at", "decision_note", "updated_at")

grants = [
    read("leave.request_leave", *SETTINGS, "leave.Adjustment", REQUEST, "leave.TimeAway"),
    *reading_directory("leave.request_leave"),
    grant("leave.request_leave", ["INSERT"], REQUEST),
    # The settings row is made on first use (one row only: `singleton`).
    grant("leave.request_leave", ["INSERT"], "leave.LeaveSettings"),
    grant("leave.request_leave", ["UPDATE"], REQUEST, columns=DECISION_COLUMNS),
    # People pages say when someone is away.
    read("people.view_directory", "leave.TimeAway"),
    grant("leave.approve_leave", ["UPDATE"], REQUEST, columns=DECISION_COLUMNS),
    write("leave.manage_leave", *SETTINGS, "leave.Adjustment"),
]

MINE = "employee_id = {schema}.people_employee_of({me})"
NOT_MINE = "employee_id IS DISTINCT FROM {schema}.people_employee_of({me})"
TEAM = "employee_id IN (SELECT {schema}.people_reports_of({me}))"
APPROVES = "{perm[leave.approve_leave]} OR {role[owner]}"
NO_APPROVAL = "leave_type_id IN (SELECT id FROM {schema}.leave_leavetype WHERE NOT needs_approval)"

policies = [
    Policy(REQUEST, "see", "SELECT", using=f"{MINE} OR {TEAM} OR {APPROVES}"),
    Policy(REQUEST, "ask", "INSERT", check=f"{MINE} AND (status = 'pending' OR {NO_APPROVAL})"),
    Policy(REQUEST, "record", "INSERT", check=f"{NOT_MINE} AND ({TEAM} OR {APPROVES})"),
    Policy(REQUEST, "cancel_own", "UPDATE", using=MINE, check=f"{MINE} AND status = 'cancelled'"),
    Policy(REQUEST, "decide", "UPDATE", using=f"{NOT_MINE} AND ({TEAM} OR {APPROVES})"),
    Policy("leave.Adjustment", "see", "SELECT", using=f"{MINE} OR {TEAM} OR {APPROVES}"),
    Policy(
        "leave.Adjustment",
        "manage",
        "ALL",
        using="{perm[leave.manage_leave]} OR {role[owner]}",
    ),
]
