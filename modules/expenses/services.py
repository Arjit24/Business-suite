"""Expenses: what views, the dashboard and other code call.

Contacts are reached through `contacts.services`; billable expenses go on an
invoice through `orders.services`, only when Orders is on.
"""

from collections import defaultdict
from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Q, QuerySet, Sum
from django.db.models.functions import TruncMonth
from django.utils import timezone

from core import modules
from core.uploads import check_photo_or_pdf
from modules.expenses.models import ZERO, Category, Expense

DEFAULT_CATEGORIES = [
    "Rent",
    "Salaries",
    "Utilities",
    "Supplies",
    "Travel",
    "Marketing",
    "Software",
    "Repairs",
    "Bank charges",
    "Other",
]
MAX_RECEIPT_BYTES = 10 * 1024 * 1024


class ExpenseError(ValueError):
    """Something can't be done; the message says why, in plain words."""


def categories(active_only: bool = False) -> QuerySet:
    """The categories, made with the usual ones the first time."""
    found = Category.objects.all()
    if not found:  # evaluated once: iterating `found` later costs no query
        for position, name in enumerate(DEFAULT_CATEGORIES):
            Category.objects.create(name=name, position=position)
        found = Category.objects.all()
    return found.filter(is_active=True) if active_only else found


def month_start(day=None) -> date:
    day = day or timezone.localdate()
    return day.replace(day=1)


def add_months(day: date, months: int) -> date:
    index = day.year * 12 + day.month - 1 + months
    return date(index // 12, index % 12 + 1, 1)


def expenses(*, user=None, query="", category=None, start=None, end=None) -> QuerySet:
    """Expenses, newest first. `user`: only the ones that person recorded."""
    found = Expense.objects.select_related("category", "vendor", "customer", "recorded_by")
    if user is not None:
        found = found.filter(recorded_by=user)
    if category is not None:
        found = found.filter(category=category)
    if start:
        found = found.filter(date__gte=start)
    if end:
        found = found.filter(date__lt=end)
    query = query.strip()
    if query:
        found = found.filter(
            Q(description__icontains=query)
            | Q(reference__icontains=query)
            | Q(vendor__name__icontains=query)
            | Q(note__icontains=query)
        )
    return found


def total(found: QuerySet) -> Decimal:
    return found.aggregate(total=Sum("amount"))["total"] or ZERO


def check_receipt(upload) -> None:
    """A receipt is a picture or a PDF, checked by its contents, up to 10 MB."""
    check_photo_or_pdf(upload, what="The receipt", max_bytes=MAX_RECEIPT_BYTES)


def save_expense(expense: Expense, *, user=None) -> Expense:
    if expense.pk and Expense.objects.filter(pk=expense.pk, invoice_id__isnull=False).exists():
        raise ExpenseError("This expense is on an invoice, so it can't be changed.")
    if expense.tax_amount > expense.amount:
        raise ExpenseError("The tax can't be more than the amount paid.")
    if expense.billable and expense.customer_id is None:
        raise ExpenseError("Choose the customer to charge it to.")
    if not expense.billable:
        expense.customer = None
    if expense._state.adding and expense.recorded_by_id is None and user is not None:
        expense.recorded_by = user
    try:
        expense.full_clean()
    except ValidationError as error:
        raise ExpenseError(" ".join(error.messages)) from error
    expense.save()
    return expense


def delete_expense(expense: Expense) -> None:
    if expense.is_invoiced:
        raise ExpenseError("This expense is on an invoice, so it can't be deleted.")
    if expense.receipt:
        expense.receipt.delete(save=False)
    expense.delete()


# --- numbers ----------------------------------------------------------------------


def by_month(months: int = 6, *, user=None) -> list[dict]:
    """Spent per month for the last `months` months, oldest first."""
    first = add_months(month_start(), -(months - 1))
    starts = [add_months(first, i) for i in range(months)]
    sums = {
        f"m{i}": Sum("amount", filter=Q(date__gte=start, date__lt=add_months(start, 1)))
        for i, start in enumerate(starts)
    }
    totals = expenses(user=user).aggregate(**sums)  # every month in one query
    return [
        {"start": start, "label": start.strftime("%b"), "total": totals[f"m{i}"] or ZERO}
        for i, start in enumerate(starts)
    ]


def by_category(start, end, *, user=None) -> list[dict]:
    rows = (
        expenses(user=user, start=start, end=end)
        .values("category__name")
        .annotate(total=Sum("amount"))
        .order_by("-total")
    )
    return [{"name": row["category__name"], "total": row["total"]} for row in rows]


def month_totals(start, end) -> dict:
    """{first of the month: spent before tax} from `start` up to, not
    including, `end`. One query, for the dashboard's overview."""
    rows = (
        Expense.objects.filter(date__gte=start, date__lt=end)
        .annotate(month=TruncMonth("date"))
        .values("month")
        .annotate(total=Sum("amount"), tax=Sum("tax_amount"))
    )
    return {
        row["month"].replace(day=1): (row["total"] or ZERO) - (row["tax"] or ZERO) for row in rows
    }


def summary(*, user=None) -> dict:
    """This month and last month, for the dashboard and the list."""
    this_month = month_start()
    last_month = add_months(this_month, -1)
    unbilled = Q(billable=True, invoice_id__isnull=True)
    found = expenses(user=user).aggregate(
        now=Sum("amount", filter=Q(date__gte=this_month)),
        before=Sum("amount", filter=Q(date__gte=last_month, date__lt=this_month)),
        unbilled=Sum("amount", filter=unbilled),
        unbilled_count=Count("pk", filter=unbilled),
    )
    now, before = found["now"] or ZERO, found["before"] or ZERO
    return {
        "this_month": now,
        "last_month": before,
        "change": None if not before else int((now - before) * 100 / before),
        "unbilled": found["unbilled"] or ZERO,
        "unbilled_count": found["unbilled_count"],
    }


# --- billable expenses → invoice ---------------------------------------------------


def orders_on() -> bool:
    return modules.is_enabled("orders")


def unbilled_by_customer() -> list[dict]:
    """Billable expenses not on an invoice yet, grouped by customer."""
    groups = defaultdict(list)
    found = expenses().filter(billable=True, invoice_id__isnull=True, customer__isnull=False)
    for expense in found:
        groups[expense.customer].append(expense)
    return [
        {"customer": customer, "expenses": items, "total": sum((e.amount for e in items), ZERO)}
        for customer, items in sorted(groups.items(), key=lambda pair: pair[0].name.lower())
    ]


@transaction.atomic
def invoice_expenses(customer_id, *, user=None) -> dict:
    """Put a customer's billable expenses on a new draft invoice, at what they
    cost (tax included, no tax added), and mark them invoiced."""
    if not orders_on():
        raise ExpenseError("Switch on Orders to invoice expenses.")
    found = list(
        Expense.objects.select_for_update()
        .filter(customer_id=customer_id, billable=True, invoice_id__isnull=True)
        .order_by("date")
    )
    if not found:
        raise ExpenseError("There are no expenses to invoice for this customer.")
    from modules.orders import services as orders

    lines = [
        {
            "description": f"{e.description} ({e.date:%d %b %Y})"[:255],
            "quantity": 1,
            "unit_price": e.amount,
        }
        for e in found
    ]
    try:
        invoice = orders.create_invoice(customer_id, lines, user=user, taxes=[])
    except orders.OrderError as error:
        raise ExpenseError(str(error)) from error
    made = orders.summary(invoice.pk)
    for expense in found:  # one by one, so each change is in the audit log
        expense.invoice_id = invoice.pk
        expense.invoice_label = made["label"][:60]
        expense.save(update_fields=["invoice_id", "invoice_label", "updated_at"])
    return made


def report(start, end) -> dict:
    """Everything spent from `start` up to, not including, `end`."""
    found = expenses(start=start, end=end)
    totals = found.aggregate(total=Sum("amount"), tax=Sum("tax_amount"), count=Count("pk"))
    return {
        "count": totals["count"],
        "total": totals["total"] or ZERO,
        "tax": totals["tax"] or ZERO,
        "by_category": by_category(start, end),
    }
