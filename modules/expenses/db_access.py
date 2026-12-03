"""Database access to expenses (core.db_access). An expense is its
recorder's own: `view_expenses` sees everyone's, `manage_expenses` changes
anyone's (and puts billable ones on invoices)."""

from contacts.db_access import reading_contacts
from core.db_access import Policy, read, write
from modules.orders.db_access import making_documents

EXPENSE = "expenses.Expense"

grants = [
    read("expenses.record_expenses", "expenses.Category"),
    write("expenses.record_expenses", EXPENSE),
    reading_contacts("expenses.record_expenses"),
    read("expenses.view_expenses", EXPENSE, "expenses.Category"),
    write("expenses.manage_expenses", EXPENSE, "expenses.Category"),
    *making_documents("expenses.manage_expenses"),
]

OWN = "recorded_by_id = {me}"
MANAGES = "{perm[expenses.manage_expenses]} OR {role[owner]}"

policies = [
    Policy(
        EXPENSE,
        "see",
        "SELECT",
        using=f"{OWN} OR {{perm[expenses.view_expenses]}} OR {MANAGES}",
    ),
    Policy(EXPENSE, "add_own", "INSERT", check=f"{OWN} OR {MANAGES}"),
    Policy(EXPENSE, "change_own", "UPDATE", using=f"{OWN} OR {MANAGES}"),
    Policy(EXPENSE, "remove_own", "DELETE", using=f"{OWN} OR {MANAGES}"),
]
