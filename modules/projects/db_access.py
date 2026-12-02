"""Database access to projects (core.db_access). Time entries are each
person's own: others see logged hours (project pages show them), but only
the person, or someone with `manage_projects`, changes them, and a running
timer is seen by its owner only."""

from contacts.db_access import reading_contacts
from core.db_access import Policy, grant, read, write
from modules.orders.db_access import making_documents

ALL = ("projects.Project", "projects.Task", "projects.TimeEntry")
ENTRY = "projects.TimeEntry"

grants = [
    read("projects.view_projects", *ALL),
    reading_contacts("projects.view_projects"),
    grant("projects.manage_tasks", ["INSERT", "UPDATE"], "projects.Task"),
    write("projects.log_time", ENTRY),
    write("projects.manage_projects", *ALL),
    # Putting billable hours on a draft invoice marks the entries invoiced.
    grant("projects.invoice_time", ["SELECT", "UPDATE"], ENTRY),
    *making_documents("projects.invoice_time"),
]

OWN = "user_id = {me}"
MANAGES = "{perm[projects.manage_projects]} OR {role[owner]}"

policies = [
    Policy(ENTRY, "logged_or_own", "SELECT", using=f"started_at IS NULL OR {OWN} OR {MANAGES}"),
    Policy(ENTRY, "add_own", "INSERT", check=f"{OWN} OR {MANAGES}"),
    Policy(ENTRY, "change_own", "UPDATE", using=f"{OWN} OR {MANAGES}"),
    Policy(
        ENTRY,
        "invoice",
        "UPDATE",
        using="{perm[projects.invoice_time]} AND started_at IS NULL",
    ),
    Policy(ENTRY, "remove_own", "DELETE", using=f"{OWN} OR {MANAGES}"),
]
