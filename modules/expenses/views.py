from datetime import date

from django.contrib import messages
from django.contrib.auth.decorators import permission_required
from django.core.paginator import Paginator
from django.db.models import Count, Sum
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from core.exports import csv_response
from modules.expenses import services
from modules.expenses.forms import CategoryForm, ExpenseForm
from modules.expenses.models import Category, Expense

RECORD = "expenses.record_expenses"
VIEW_ALL = "expenses.view_expenses"
MANAGE = "expenses.manage_expenses"
PAGE_SIZE = 50


def _mine_only(request):
    """None (everyone's) for people who may see all expenses, else the user."""
    return None if request.user.has_perm(VIEW_ALL) else request.user


def _month(request):
    try:
        return services.month_start(date.fromisoformat(request.GET.get("month", "") + "-01"))
    except ValueError:
        return None


def _filtered(request):
    month = _month(request)
    category = None
    if request.GET.get("category"):
        category = Category.objects.filter(pk=request.GET["category"]).first()
    found = services.expenses(
        user=_mine_only(request),
        query=request.GET.get("q", ""),
        category=category,
        start=month,
        end=services.add_months(month, 1) if month else None,
    )
    return found, month, category


@permission_required(RECORD, raise_exception=True)
@require_safe
def expense_list(request):
    found, month, category = _filtered(request)
    numbers = found.aggregate(count=Count("pk"), total=Sum("amount"))
    paginator = Paginator(found, PAGE_SIZE)
    paginator.count = numbers["count"]  # known already: saves the paginator's own count
    page = paginator.get_page(request.GET.get("page"))
    mine = _mine_only(request)
    months = services.by_month(user=mine)
    chart_month = month or services.month_start()
    query = request.GET.copy()
    query.pop("page", None)
    return render(
        request,
        "expenses/list.html",
        {
            "page": page,
            "total": numbers["total"] or services.ZERO,
            "summary": services.summary(user=mine),
            "months": months,
            "month_max": max((m["total"] for m in months), default=0),
            "split": services.by_category(
                chart_month, services.add_months(chart_month, 1), user=mine
            ),
            "chart_month": chart_month,
            "month": month,
            "category": category,
            "categories": services.categories(),
            "q": request.GET.get("q", ""),
            "query": query.urlencode(),
            "mine": mine is not None,
            "month_choices": [m["start"] for m in reversed(months)],
        },
    )


@permission_required(RECORD, raise_exception=True)
@require_safe
def export(request):
    found, _month_start, _category = _filtered(request)
    columns = [
        "Date",
        "Category",
        "Description",
        "Amount",
        "Tax included",
        "Paid by",
        "Paid to",
        "Reference",
        "Customer",
        "Invoice",
    ]
    rows = [
        [
            e.date.isoformat(),
            e.category.name,
            e.description,
            e.amount,
            e.tax_amount,
            e.get_method_display(),
            e.vendor.name if e.vendor else "",
            e.reference,
            e.customer.name if e.customer else "",
            e.invoice_label,
        ]
        for e in found
    ]
    return csv_response(f"expenses-{timezone.localdate().isoformat()}.csv", columns, rows)


def _visible(request, pk):
    expense = get_object_or_404(
        Expense.objects.select_related("category", "vendor", "customer", "recorded_by"), pk=pk
    )
    if not request.user.has_perm(VIEW_ALL) and expense.recorded_by_id != request.user.pk:
        raise Http404
    return expense


def _can_change(request, expense):
    return request.user.has_perm(MANAGE) or expense.recorded_by_id == request.user.pk


@permission_required(RECORD, raise_exception=True)
@require_safe
def expense_detail(request, pk):
    expense = _visible(request, pk)
    invoice = None
    if expense.invoice_id and services.orders_on():
        from modules.orders import services as orders

        invoice = orders.summary(expense.invoice_id)
    return render(
        request,
        "expenses/expense.html",
        {"expense": expense, "can_change": _can_change(request, expense), "invoice": invoice},
    )


@permission_required(RECORD, raise_exception=True)
@require_safe
def receipt(request, pk):
    """The receipt file, for people who may see the expense. Pictures and PDFs
    show in the browser; nothing else is ever stored."""
    expense = _visible(request, pk)
    if not expense.receipt:
        raise Http404
    response = FileResponse(expense.receipt.open("rb"))
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "private, max-age=3600"
    return response


@permission_required(RECORD, raise_exception=True)
@require_http_methods(["GET", "POST"])
def expense_edit(request, pk=None):
    expense = _visible(request, pk) if pk else None
    if expense and not _can_change(request, expense):
        raise Http404
    if expense and expense.is_invoiced:
        messages.error(request, "This expense is on an invoice, so it can't be changed.")
        return redirect(expense)
    form = ExpenseForm(request.POST or None, request.FILES or None, instance=expense)
    if request.method == "POST" and form.is_valid():
        try:
            saved = services.save_expense(form.save(commit=False), user=request.user)
        except services.ExpenseError as error:
            form.add_error(None, str(error))
        else:
            messages.success(request, f"Saved “{saved.description}”.")
            return redirect("expenses:index") if "another" in request.POST else redirect(saved)
    return render(request, "expenses/form.html", {"form": form, "expense": expense})


@permission_required(RECORD, raise_exception=True)
@require_POST
def expense_delete(request, pk):
    expense = _visible(request, pk)
    if not _can_change(request, expense):
        raise Http404
    try:
        services.delete_expense(expense)
    except services.ExpenseError as error:
        messages.error(request, str(error))
        return redirect(expense)
    messages.success(request, f"Deleted “{expense.description}”.")
    return redirect("expenses:index")


@permission_required(MANAGE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def to_invoice(request):
    if request.method == "POST":
        try:
            made = services.invoice_expenses(request.POST.get("customer"), user=request.user)
        except (services.ExpenseError, ValueError) as error:
            messages.error(request, str(error))
        else:
            messages.success(request, f"{made['label']} made from the expenses.")
            return redirect(made["url"])
        return redirect("expenses:to_invoice")
    return render(
        request,
        "expenses/to_invoice.html",
        {"groups": services.unbilled_by_customer(), "orders_on": services.orders_on()},
    )


@permission_required(MANAGE, raise_exception=True)
@require_safe
def category_list(request):
    return render(request, "expenses/categories.html", {"categories": services.categories()})


@permission_required(MANAGE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def category_edit(request, pk=None):
    category = get_object_or_404(Category, pk=pk) if pk else None
    form = CategoryForm(request.POST or None, instance=category)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Category saved.")
        return redirect("expenses:categories")
    return render(request, "expenses/category_form.html", {"form": form, "category": category})
