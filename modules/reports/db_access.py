"""Database access for reports (core.db_access): each module's report
service reads that module's tables, as whoever has `view_reports`."""

from core.db_access import Policy, read
from modules.inventory.db_access import reading_inventory
from modules.orders.db_access import reading_orders

REPORTS = "reports.view_reports"

grants = [
    *reading_orders(REPORTS),
    reading_inventory(REPORTS),
    read(REPORTS, "expenses.Expense", "expenses.Category"),
    read(REPORTS, "projects.Project", "projects.TimeEntry"),
]

policies = [
    # Expense totals cover everyone's expenses.
    Policy("expenses.Expense", "reports", "SELECT", using="{perm[reports.view_reports]}"),
]
