from django.contrib import messages
from django.contrib.auth.decorators import permission_required
from django.core.paginator import Paginator
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from core.account_middleware import saves_nothing
from core.exports import csv_response
from core.models import BusinessProfile
from modules.orders import pdf, services
from modules.orders import taxes as line_taxes
from modules.orders.forms import (
    DocumentForm,
    LineFormSet,
    NumberSequenceFormSet,
    PaymentForm,
    TaxRateForm,
    line_initial,
)
from modules.orders.models import (
    ISSUED_KINDS,
    NUMBERED_ON_ISSUE,
    URL_KINDS,
    Document,
    Kind,
    Payment,
    Status,
    TaxRate,
)

VIEW = "orders.view_orders"
MANAGE = "orders.manage_orders"
PAY = "orders.record_payments"
SETTINGS = "orders.manage_order_settings"
PAGE_SIZE = 50
KIND_FROM_URL = {slug: kind for kind, slug in URL_KINDS.items()}
NEW_LINES = 3
STATUS_FILTERS = {
    Kind.QUOTE: [Status.DRAFT, Status.SENT, Status.ACCEPTED, Status.DECLINED],
    Kind.ORDER: [Status.OPEN, Status.FULFILLED, Status.CANCELLED],
    Kind.INVOICE: [Status.DRAFT, "unpaid", "overdue", Status.ISSUED, Status.VOID],
    Kind.CREDIT_NOTE: [Status.DRAFT, "unpaid", Status.ISSUED, Status.VOID],
    Kind.PURCHASE_ORDER: [
        Status.DRAFT,
        Status.ORDERED,
        Status.PARTIAL,
        Status.RECEIVED,
        Status.CANCELLED,
    ],
    Kind.BILL: [Status.DRAFT, "unpaid", "overdue", Status.ISSUED, Status.VOID],
}
FILTER_LABELS = {"unpaid": "Unpaid", "overdue": "Overdue", **dict(Status.choices)}


def _in_menu(request, kind):
    """Show the page under its kind's list in the sidebar."""
    request.menu_path = reverse("orders:list", args=[URL_KINDS[kind]])


def _kind(slug):
    try:
        return KIND_FROM_URL[slug]
    except KeyError:
        raise Http404 from None


@permission_required(VIEW, raise_exception=True)
@require_safe
def index(request):
    return redirect("orders:list", kind=URL_KINDS[Kind.INVOICE])


# What an empty list says, by kind: what the document is for.
EMPTY_HINTS = {
    Kind.QUOTE: "Send a customer a price before they agree. Once they do, it becomes an "
    "order or an invoice in one click.",
    Kind.ORDER: "Record what a customer has agreed to buy, then deliver it and invoice it.",
    Kind.INVOICE: "Bill a customer for what you sold. Print it, email it as a PDF and "
    "record payments as they come in.",
    Kind.CREDIT_NOTE: "Give a customer money back, or take it off what they owe. Open the "
    "invoice and choose Make credit note.",
    Kind.PURCHASE_ORDER: "Order stock or services from a vendor; receiving it adds the stock.",
    Kind.BILL: "Record what vendors charge you, and pay it on time.",
}


def _first_contact_needed(request, page, q, status) -> bool:
    """An empty, unfiltered list in a business with no contacts yet: every
    document is for a contact, so adding one is the next step. (Orders
    depends on Contacts, so it is on.)"""
    if page.object_list or q or status or not request.user.has_perm("contacts.manage_contacts"):
        return False
    from contacts import services as contacts

    return not contacts.search_contacts().exists()


@permission_required(VIEW, raise_exception=True)
@require_safe
def document_list(request, kind):
    kind = _kind(kind)
    status = request.GET.get("status", "")
    q = request.GET.get("q", "")
    found = services.documents(kind, status=status, query=q)
    page = Paginator(found, PAGE_SIZE).get_page(request.GET.get("page"))
    query = request.GET.copy()
    query.pop("page", None)
    return render(
        request,
        "orders/list.html",
        {
            "kind": kind,
            "kind_label": Kind(kind).label,
            "kind_slug": URL_KINDS[kind],
            "empty_hint": EMPTY_HINTS.get(kind, ""),
            "needs_contact": _first_contact_needed(request, page, q, status),
            "page": page,
            "q": q,
            "status": status,
            "statuses": [
                (s, "To refund" if kind == Kind.CREDIT_NOTE and s == "unpaid" else FILTER_LABELS[s])
                for s in STATUS_FILTERS[kind]
            ],
            "can_create": kind != Kind.CREDIT_NOTE,
            "has_balance": kind in ISSUED_KINDS,
            "query": query.urlencode(),
            "tabs": [(URL_KINDS[k], k.label) for k in Kind],
            "summary": services.unpaid_summary(kind) if kind in (Kind.INVOICE, Kind.BILL) else None,
        },
    )


@permission_required(VIEW, raise_exception=True)
@require_safe
def export(request, kind):
    kind = _kind(kind)
    columns = [
        "number",
        "status",
        "date",
        "due",
        "contact",
        "reference",
        "currency",
        "subtotal",
        "tax",
        "total",
        "paid",
        "credited",
        "balance",
    ]
    rows = (
        [
            d.number,
            d.status_label,
            d.issue_date,
            d.due_date or "",
            d.contact_name,
            d.reference,
            d.currency,
            d.subtotal,
            d.tax_total,
            d.total,
            d.amount_paid,
            d.amount_credited,
            d.balance,
        ]
        for d in services.documents(kind).order_by("issue_date", "number")
    )
    filename = f"{URL_KINDS[kind]}-{timezone.localdate().isoformat()}.csv"
    return csv_response(filename, columns, rows)


@permission_required(VIEW, raise_exception=True)
@require_safe
def detail(request, pk):
    # The page and its flow chart both list the documents made from this one, and
    # what can be done next depends on its lines.
    found = Document.objects.select_related("source").prefetch_related("derived", "lines")
    document = get_object_or_404(found, pk=pk)
    actions = services.actions(document)
    names = {action.name for action in actions}
    _in_menu(request, document.kind)
    return render(
        request,
        "orders/detail.html",
        {
            "document": document,
            "lines": document.lines.all(),
            "taxes": document.taxes.all(),
            "payments": document.payments.all(),
            "derived": document.derived.all(),
            "actions": [a for a in actions if a.name not in ("pay", "receive", "convert")],
            "conversions": [(a, URL_KINDS[a.target]) for a in actions if a.name == "convert"],
            "can_pay": "pay" in names,
            "can_receive": "receive" in names,
            "can_edit": services.can_edit(document),
            "can_delete": services.can_delete(document),
            "kind_slug": URL_KINDS[document.kind],
            "stock_note": _stock_note(document),
            "lifecycle": services.lifecycle(document),
            "business": BusinessProfile.current() or BusinessProfile.get(),
        },
    )


def _stock_note(document):
    if not services.inventory_on():
        return ""
    if document.stock_applied:
        if document.is_credit:
            return "The goods are back in stock."
        return (
            "Stock for this document has been taken out."
            if document.is_sale
            else ("Stock for this document has been received.")
        )
    return ""


def _editor(request, kind, document=None):
    """The create/edit page. Buttons: Save, and without JavaScript Recalculate
    (fill prices, show totals) and Add lines."""
    _in_menu(request, kind)
    form = DocumentForm(request.POST or None, instance=document, kind=kind)
    choices = line_taxes.line_choices(form.rates, document)
    if request.method == "POST":
        data = request.POST
        if "add_lines" in data:
            data = data.copy()
            data["lines-TOTAL_FORMS"] = str(int(data.get("lines-TOTAL_FORMS", 0)) + NEW_LINES)
        formset = LineFormSet(data, prefix="lines", tax_choices=choices)
    else:
        initial = line_initial(document, choices, form.usual) if document else []
        formset = LineFormSet(
            initial=initial + [{}] * (NEW_LINES if not document else 1),
            prefix="lines",
            tax_choices=choices,
        )
    preview = (document.subtotal, document.taxes.all(), document.total) if document else None
    submitted = request.method == "POST" and "add_lines" not in request.POST
    if submitted and form.is_valid() and formset.is_valid():
        try:
            lines = [services.fill_from_product(line, kind) for line in formset.lines()]
        except services.OrderError as error:
            form.add_error(None, str(error))
        else:
            if "recalculate" not in request.POST:
                return _save(request, form, kind, lines, document)
            preview = _totals(form, lines, kind, document)
            labels = services.product_labels(line["product_id"] for line in lines)
            formset = LineFormSet(
                initial=[_as_initial(line, labels) for line in lines] + [{}],
                prefix="lines",
                tax_choices=choices,
            )
    return render(
        request,
        "orders/edit.html",
        {
            "form": form,
            "formset": formset,
            "document": document,
            "kind": kind,
            "kind_label": Kind(kind).label,
            "kind_slug": URL_KINDS[kind],
            "preview": preview,
            "has_products": services.has_products(),
            "has_taxes": len(choices) > 2,  # more than "Usual" and "No tax"
            "numbered_on_issue": kind in NUMBERED_ON_ISSUE and not (document and document.number),
        },
    )


def _totals(form, lines, kind, document):
    """The totals of lines not saved yet, with taxes split as they will be."""
    contact = form.cleaned_data.get("contact")
    unsaved = Document(
        kind=kind,
        contact=contact or (document.contact if document else None),
        source=document.source if document else None,
    )
    return services.compute_totals(lines, form.selected_taxes(), unsaved)


@saves_nothing
@permission_required(MANAGE, raise_exception=True)
@require_POST
def preview(request, kind):
    """The totals while the lines are being typed (HTMX): the lines that make
    sense so far, added up. Saves nothing."""
    kind = _kind(kind)
    document = None
    if request.GET.get("document"):
        document = get_object_or_404(
            Document, pk=services.as_uuid(request.GET["document"]), kind=kind
        )
    form = DocumentForm(request.POST, instance=document, kind=kind)
    form.is_valid()  # what's filled in so far is in cleaned_data either way
    choices = line_taxes.line_choices(form.rates, document)
    formset = LineFormSet(request.POST, prefix="lines", tax_choices=choices)
    formset.is_valid()
    lines = []
    for line in formset.forms:
        if not line.is_valid() or line.is_blank or line.cleaned_data.get("DELETE"):
            continue
        line = line.as_line()
        try:
            has_price = line["unit_price"] is not None
            lines.append(line if has_price else services.fill_from_product(line, kind))
        except services.OrderError:
            continue
    totals = _totals(form, lines, kind, document) if lines else None
    return render(request, "orders/_totals.html", {"preview": totals})


@permission_required(MANAGE, raise_exception=True)
@require_safe
def products(request):
    """Products matching what's typed on a line, as JSON."""
    kind = _kind(request.GET.get("kind", ""))
    found = services.search_products(request.GET.get("q", ""), kind)
    return JsonResponse({"products": found})


def _as_initial(line, labels):
    product = str(line["product_id"]) if line.get("product_id") else ""
    return {
        "product": product,
        "product_text": labels.get(product, ""),
        "from_line": line.get("from_line"),
        "description": line["description"],
        "quantity": line["quantity"],
        "unit_price": line.get("unit_price"),
        "discount_percent": line.get("discount_percent") or None,
        "tax": line.get("tax"),
    }


def _save(request, form, kind, lines, document):
    fields = {
        name: form.cleaned_data[name]
        for name in ("issue_date", "due_date", "reference", "terms", "notes", "restock")
        if name in form.cleaned_data
    }
    taxes, contact = form.selected_taxes(), form.cleaned_data.get("contact")
    try:
        if document is None:
            document = services.create_document(
                kind, contact=contact, lines=lines, taxes=taxes, user=request.user, **fields
            )
        else:
            document = services.update_document(
                document, contact=contact, lines=lines, taxes=taxes, **fields
            )
        messages.success(request, f"Saved {_named(document)}.")
    except services.OrderError as error:
        messages.error(request, str(error))
        return redirect(document) if document else redirect("orders:list", kind=URL_KINDS[kind])
    return redirect(document)


def _named(document) -> str:
    """The document in a sentence: "Invoice INV-0001", or "the draft invoice"."""
    if document.number:
        return str(document)
    return f"the draft {document.get_kind_display().lower()}"


@permission_required(MANAGE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def create(request, kind):
    kind = _kind(kind)
    if kind == Kind.CREDIT_NOTE:
        messages.info(request, "Open the invoice to credit, and choose Make credit note.")
        return redirect("orders:list", kind=URL_KINDS[Kind.INVOICE])
    return _editor(request, kind)


@permission_required(MANAGE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def edit(request, pk):
    document = get_object_or_404(Document, pk=pk)
    if not services.can_edit(document):
        messages.error(request, f"{document} can't be changed any more.")
        return redirect(document)
    return _editor(request, document.kind, document)


ACTIONS = {
    "send": services.mark_sent,
    "accept": services.accept,
    "decline": services.decline,
    "fulfil": services.fulfil,
    "issue": services.issue,
    "cancel": services.cancel,
    "void": services.void,
}
DONE = {
    "send": "{doc} marked as sent.",
    "accept": "{doc} accepted.",
    "decline": "{doc} declined.",
    "fulfil": "{doc} fulfilled.",
    "issue": "{doc} issued.",
    "cancel": "{doc} cancelled.",
    "void": "{doc} is void.",
}


@permission_required(MANAGE, raise_exception=True)
@require_POST
def action(request, pk, name):
    document = get_object_or_404(Document, pk=pk)
    if name not in ACTIONS:
        raise Http404
    try:
        document = ACTIONS[name](document)
    except services.OrderError as error:
        messages.error(request, str(error))
    else:
        messages.success(request, DONE[name].format(doc=document))
    return redirect(document)


@permission_required(MANAGE, raise_exception=True)
@require_POST
def convert(request, pk, kind):
    document = get_object_or_404(Document, pk=pk)
    try:
        made = services.convert(document, _kind(kind), user=request.user)
    except services.OrderError as error:
        messages.error(request, str(error))
        return redirect(document)
    if made.kind == Kind.CREDIT_NOTE:
        messages.success(
            request, f"Keep the lines of {document} to credit and remove the rest, then issue it."
        )
        return redirect("orders:edit", pk=made.pk)
    messages.success(request, f"Made {_named(made)} from {document}.")
    return redirect(made)


@permission_required(MANAGE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def delete(request, pk):
    document = get_object_or_404(Document, pk=pk)
    if request.method == "POST":
        try:
            services.delete_document(document)
        except services.OrderError as error:
            messages.error(request, str(error))
            return redirect(document)
        messages.success(request, f"Deleted {_named(document)}.")
        return redirect("orders:list", kind=URL_KINDS[document.kind])
    return render(
        request,
        "orders/confirm_delete.html",
        {"document": document, "can_delete": services.can_delete(document)},
    )


@permission_required(MANAGE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def receive(request, pk):
    document = get_object_or_404(Document, pk=pk, kind=Kind.PURCHASE_ORDER)
    _in_menu(request, document.kind)
    lines = list(document.lines.all())
    locations = []
    if services.inventory_on():
        from modules.inventory import services as stock

        locations = list(stock.active_locations())
    if request.method == "POST":
        location = next(
            (loc for loc in locations if str(loc.pk) == request.POST.get("location")), None
        )
        quantities = {str(line.pk): request.POST.get(f"line-{line.pk}") or 0 for line in lines}
        try:
            services.receive(document, quantities, location=location)
        except (services.OrderError, ArithmeticError, ValueError) as error:
            messages.error(request, str(error) or "Check the amounts.")
        else:
            messages.success(request, f"Goods received for {document}.")
            return redirect(document)
    return render(
        request,
        "orders/receive.html",
        {"document": document, "lines": lines, "locations": locations},
    )


@permission_required(PAY, raise_exception=True)
@require_http_methods(["GET", "POST"])
def payment_create(request, pk):
    document = get_object_or_404(Document, pk=pk)
    _in_menu(request, document.kind)
    if not services.allowed(document, "pay"):
        messages.error(request, f"{document} isn't waiting for a payment.")
        return redirect(document)
    form = PaymentForm(request.POST or None, initial={"amount": document.balance})
    if request.method == "POST" and form.is_valid():
        try:
            services.record_payment(document, **form.cleaned_data)
        except services.OrderError as error:
            form.add_error("amount", str(error))
        else:
            what = "Refund" if document.is_credit else "Payment"
            messages.success(request, f"{what} recorded for {document}.")
            return redirect(document)
    return render(request, "orders/payment_form.html", {"form": form, "document": document})


@permission_required(PAY, raise_exception=True)
@require_POST
def payment_delete(request, pk):
    payment = get_object_or_404(Payment.objects.select_related("document"), pk=pk)
    document = payment.document
    try:
        services.delete_payment(payment)
    except services.OrderError as error:
        messages.error(request, str(error))
    else:
        what = "Refund" if document.is_credit else "Payment"
        messages.success(request, f"{what} removed from {document}.")
    return redirect(document)


# --- settings ---------------------------------------------------------------


@permission_required(SETTINGS, raise_exception=True)
@require_safe
def tax_rates(request):
    return render(request, "orders/tax_rates.html", {"rates": TaxRate.objects.all()})


@permission_required(SETTINGS, raise_exception=True)
@require_http_methods(["GET", "POST"])
def tax_rate_edit(request, pk=None):
    rate = get_object_or_404(TaxRate, pk=pk) if pk else None
    form = TaxRateForm(request.POST or None, instance=rate)
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        messages.success(request, f"Saved {saved}.")
        return redirect("orders:tax_rates")
    return render(request, "orders/tax_rate_form.html", {"form": form, "rate": rate})


@permission_required(SETTINGS, raise_exception=True)
@require_http_methods(["GET", "POST"])
def numbering(request):
    request.menu_path = reverse("orders:tax_rates")
    for kind in Kind:
        services.sequence(kind)
    formset = NumberSequenceFormSet(request.POST or None, prefix="seq")
    if request.method == "POST" and formset.is_valid():
        formset.save()
        messages.success(request, "Numbering saved.")
        return redirect("orders:numbering")
    return render(request, "orders/numbering.html", {"formset": formset})


@permission_required(VIEW, raise_exception=True)
@require_safe
def document_pdf(request, pk):
    document = get_object_or_404(Document, pk=pk)
    response = HttpResponse(pdf.render(document), content_type="application/pdf")
    disposition = "attachment" if request.GET.get("download") else "inline"
    response["Content-Disposition"] = f'{disposition}; filename="{document.file_name}"'
    return response


@permission_required(MANAGE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def email_document(request, pk):
    """Email the document as a PDF to the customer (or supplier)."""
    from core import mailer
    from modules.orders import emails

    document = get_object_or_404(Document, pk=pk)
    _in_menu(request, document.kind)
    reason = emails.can_email(document)
    start = emails.defaults(document)
    values = {key: request.POST.get(key, start[key]) for key in ("to", "subject", "message")}
    if request.method == "POST" and not reason:
        try:
            sent = emails.send_document(document, user=request.user, **values)
        except emails.EmailError as error:
            messages.error(request, str(error))
        else:
            messages.success(
                request,
                f"{document} emailed to {values['to']}."
                if sent
                else f"{document} will be emailed to {values['to']} "
                "from an Owner's computer, the next time one is open.",
            )
            return redirect(document)
    return render(
        request,
        "orders/email.html",
        {
            "document": document,
            "values": values,
            "reason": reason,
            "set_up": mailer.is_set_up(),
            "sender": mailer.sender(),
        },
    )


# --- recurring invoices -----------------------------------------------------


@permission_required(VIEW, raise_exception=True)
@require_safe
def recurring_list(request):
    from modules.orders.models import RecurringInvoice

    schedules = RecurringInvoice.objects.select_related("template", "last_document")
    return render(request, "orders/recurring.html", {"schedules": schedules})


@permission_required(MANAGE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def recurring_edit(request, pk=None, invoice=None):
    from modules.orders import recurring
    from modules.orders.forms import RecurringForm
    from modules.orders.models import RecurringInvoice

    request.menu_path = reverse("orders:recurring")
    schedule = get_object_or_404(RecurringInvoice, pk=pk) if pk else None
    template = schedule.template if schedule else get_object_or_404(Document, pk=invoice)
    initial = {}
    if schedule is None:
        start = template.issue_date
        initial = {
            "starts_on": recurring.occurrence(
                RecurringInvoice(starts_on=start, every="month", interval=1), 1
            )
        }
    form = RecurringForm(request.POST or None, instance=schedule, initial=initial)
    if request.method == "POST" and form.is_valid():
        saved = form.save(commit=False)
        saved.template = template
        try:
            recurring.save_schedule(saved)
        except recurring.RecurringError as error:
            form.add_error(None, str(error))
        else:
            messages.success(
                request,
                f"{template.contact_name}: a copy every {saved.describe_every()}, "
                f"next on {saved.next_on:%d %b %Y}.",
            )
            return redirect("orders:recurring")
    return render(
        request,
        "orders/recurring_form.html",
        {"form": form, "schedule": schedule, "template": template},
    )


@permission_required(MANAGE, raise_exception=True)
@require_POST
def recurring_toggle(request, pk):
    from modules.orders.models import RecurringInvoice

    schedule = get_object_or_404(RecurringInvoice, pk=pk)
    if request.POST.get("action") == "delete":
        schedule.delete()
        messages.success(request, "Stopped. The invoices already made are kept.")
    else:
        schedule.is_active = not schedule.is_active
        schedule.save(update_fields=["is_active", "updated_at"])
        messages.success(request, "Running again." if schedule.is_active else "Paused.")
    return redirect("orders:recurring")
