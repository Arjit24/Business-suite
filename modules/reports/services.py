"""Reports: numbers from every switched-on module for one period. Each module
works out its own figures in its services; nothing here reads their tables."""

from datetime import date, timedelta
from decimal import Decimal

from django.utils import timezone

from core import modules

ZERO = Decimal("0")
PERIODS = [
    ("this_month", "This month"),
    ("last_month", "Last month"),
    ("this_quarter", "This quarter"),
    ("last_quarter", "Last quarter"),
    ("this_year", "This year"),
    ("last_year", "Last year"),
    ("custom", "Choose dates"),
]


def _add_months(day: date, months: int) -> date:
    index = day.year * 12 + day.month - 1 + months
    return date(index // 12, index % 12 + 1, 1)


def period(key: str, start: str = "", end: str = "", today=None) -> tuple[date, date, str]:
    """(first day, day after the last, label) for a period key. "custom"
    takes ISO dates; `end` there is the last day, included."""
    today = today or timezone.localdate()
    month = today.replace(day=1)
    quarter = date(today.year, 3 * ((today.month - 1) // 3) + 1, 1)
    year = date(today.year, 1, 1)
    if key == "last_month":
        first, after = _add_months(month, -1), month
    elif key == "this_quarter":
        first, after = quarter, _add_months(quarter, 3)
    elif key == "last_quarter":
        first, after = _add_months(quarter, -3), quarter
    elif key == "this_year":
        first, after = year, date(today.year + 1, 1, 1)
    elif key == "last_year":
        first, after = date(today.year - 1, 1, 1), year
    elif key == "custom":
        try:
            first, last = date.fromisoformat(start), date.fromisoformat(end)
        except ValueError:
            return period("this_month", today=today)
        if last < first:
            first, last = last, first
        return first, last + timedelta(days=1), f"{first:%d %b %Y} – {last:%d %b %Y}"
    else:
        first, after = month, _add_months(month, 1)
    last = after - timedelta(days=1)
    return first, after, f"{first:%d %b %Y} – {last:%d %b %Y}"


def build(first: date, after: date) -> dict:
    """Every section whose module is on."""
    data = {"first": first, "after": after}
    if modules.is_enabled("orders"):
        from modules.orders import services as orders

        data["sales"] = orders.report("invoice", first, after)
        data["purchases"] = orders.report("bill", first, after)
    if modules.is_enabled("expenses"):
        from modules.expenses import services as expenses

        data["expenses"] = expenses.report(first, after)
    if modules.is_enabled("inventory"):
        from modules.inventory import services as inventory

        data["stock"] = inventory.stock_value_by_category()
        data["stock_total"] = sum((row["value"] for row in data["stock"]), ZERO)
    if modules.is_enabled("projects"):
        from modules.projects import services as projects

        data["hours"] = projects.hours_report(first, after)
    if "sales" in data or "expenses" in data:
        income = data["sales"]["subtotal"] if "sales" in data else ZERO
        bought = data["purchases"]["subtotal"] if "purchases" in data else ZERO
        spent = data["expenses"]["total"] - data["expenses"]["tax"] if "expenses" in data else ZERO
        data["profit"] = {
            "income": income,
            "bought": bought,
            "spent": spent,
            "profit": income - bought - spent,
        }
    return data


def csv_rows(section: str, data: dict) -> tuple[list[str], list[list]]:
    """Columns and rows for one section's CSV download."""
    if section in ("sales", "purchases") and section in data:
        part = data[section]
        who = "Customer" if section == "sales" else "Supplier"
        return (
            [who, "Documents", "Total"],
            [[r["contact_name"], r["count"], r["total"]] for r in part["by_contact"]],
        )
    if section == "products" and "sales" in data:
        return (
            ["SKU", "Item", "Quantity", "Amount"],
            [
                [r["sku"], r["description"], r["quantity"], r["amount"]]
                for r in data["sales"]["by_product"]
            ],
        )
    if section == "expenses" and "expenses" in data:
        return (
            ["Category", "Total"],
            [[r["name"], r["total"]] for r in data["expenses"]["by_category"]],
        )
    if section == "stock" and "stock" in data:
        return (
            ["Category", "Units", "Value at cost"],
            [[r["category"], r["units"], r["value"]] for r in data["stock"]],
        )
    if section == "hours" and "hours" in data:
        return (
            ["Project", "Hours", "Billable hours"],
            [[r["project"], r["hours"], r["billable"]] for r in data["hours"]],
        )
    return [], []
