"""Reports: numbers from every switched-on module for one period. Each module
works out its own figures in its services; nothing here reads their tables."""

from datetime import date, timedelta  # noqa: F401
from decimal import Decimal

from django.utils import timezone

from core import modules
from core.periods import PERIODS, add_months, period  # noqa: F401 (used by the views)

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
        goods = bought = ZERO
        if "sales" in data:
            totals = orders.month_totals(first, after)
            goods = sum(totals["goods"].values(), ZERO)
            bought = sum(totals["bill"].values(), ZERO)
        spent = data["expenses"]["total"] - data["expenses"]["tax"] if "expenses" in data else ZERO
        data["profit"] = {
            "income": income,
            "goods": goods,  # what the goods sold cost
            "bought": bought,  # bills for anything not kept in stock
            "spent": spent,
            "profit": income - goods - bought - spent,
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


def overview(months: int = 6, today=None) -> dict:
    """The dashboard's view of the business: sales, costs (what the goods sold
    cost, other bills and expenses) and the profit between them, all before tax,
    for each of the last `months` months, this month, last month and this year so
    far. A few queries per module, whatever the number of months."""
    today = today or timezone.localdate()
    this_month = today.replace(day=1)
    year_start = this_month.replace(month=1)
    first = min(add_months(this_month, 1 - months), year_start)
    after = add_months(this_month, 1)
    sales = goods = bought = spent = {}
    if modules.is_enabled("orders"):
        from modules.orders import services as orders

        totals = orders.month_totals(first, after)
        sales, goods, bought = totals["invoice"], totals["goods"], totals["bill"]
    if modules.is_enabled("expenses"):
        from modules.expenses import services as expenses

        spent = expenses.month_totals(first, after)

    def figures(month_starts):
        row = {
            "sales": sum((sales.get(m, ZERO) for m in month_starts), ZERO),
            "goods": sum((goods.get(m, ZERO) for m in month_starts), ZERO),
            "bought": sum((bought.get(m, ZERO) for m in month_starts), ZERO),
            "spent": sum((spent.get(m, ZERO) for m in month_starts), ZERO),
        }
        row["costs"] = row["goods"] + row["bought"] + row["spent"]
        row["profit"] = row["sales"] - row["costs"]
        row["margin"] = round(100 * row["profit"] / row["sales"]) if row["sales"] else None
        return row

    every = []
    month = first
    while month < after:
        every.append(month)
        month = add_months(month, 1)
    shown = []
    for start in every[-months:]:
        row = figures([start])
        row.update(month=start, label=f"{start:%b}", is_current=start == this_month)
        shown.append(row)
    year = figures([m for m in every if m >= year_start])
    # Where the year's sales went: shares of the bigger of sales and costs.
    base = max(year["sales"], year["costs"])
    year["split"] = {
        key: round(100 * max(year[key], ZERO) / base, 1) if base else 0
        for key in ("goods", "bought", "spent", "profit")
    }
    return {
        "months": shown,
        "max": max((max(r["sales"], r["costs"]) for r in shown), default=ZERO),
        "this_month": figures([this_month]),
        "last_month": figures([add_months(this_month, -1)]),
        "year": year,
        "has_orders": modules.is_enabled("orders"),
        "has_expenses": modules.is_enabled("expenses"),
    }
