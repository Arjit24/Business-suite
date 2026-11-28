"""Reports: numbers from every switched-on module for one period. Each module
works out its own figures in its services; nothing here reads their tables."""

from datetime import date, timedelta  # noqa: F401
from decimal import Decimal

from core import modules
from core.periods import PERIODS, period  # noqa: F401 (used by the views)

ZERO = Decimal("0")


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
