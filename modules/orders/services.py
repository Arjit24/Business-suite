"""The way to work with quotes, orders, invoices, purchase orders and bills.

Other modules (CRM) use these functions, never `modules.orders.models`.

Stock: when Inventory is on, stock leaves when a sales order is fulfilled, or
when an invoice is issued that didn't come from a fulfilled order. Stock
arrives when a purchase order is received, or when a bill is recorded that
didn't come from a purchase order. Voiding puts it back. Orders only reaches
Inventory through `modules.inventory.services`.
"""

from dataclasses import dataclass
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, F, Q, QuerySet, Sum
from django.db.models.functions import TruncMonth
from django.utils import timezone

from contacts import services as contacts
from core import modules
from core.models import BusinessProfile
from modules.orders.models import DEFAULT_PREFIXES as _PREFIXES
from modules.orders.models import (
    FIRST_STATUS,
    PAYABLE_KINDS,
    PURCHASE_KINDS,
    SALES_KINDS,
    ZERO,
    Document,
    DocumentLine,
    DocumentTax,
    Kind,
    NumberSequence,
    Payment,
    Status,
    TaxRate,
    money,
)

SOURCE_TYPE = "orders.document"
CONVERSIONS = {
    Kind.QUOTE: (Kind.ORDER, Kind.INVOICE),
    Kind.ORDER: (Kind.INVOICE,),
    Kind.PURCHASE_ORDER: (Kind.BILL,),
}
LINE_FIELDS = (
    "product_id",
    "sku",
    "description",
    "quantity",
    "unit",
    "unit_price",
    "discount_percent",
)


class OrderError(ValueError):
    """An action isn't possible; the message says why."""


@dataclass(frozen=True)
class Action:
    name: str
    label: str
    target: str = ""  # for conversions: the kind to make


# --- helpers ----------------------------------------------------------------


def inventory_on() -> bool:
    return modules.is_enabled("inventory")


def _stock():
    from modules.inventory import services as stock

    return stock


def _stock_lines(document):
    return [
        {"product_id": line.product_id, "quantity": line.quantity}
        for line in document.lines.all()
        if line.product_id
    ]


def _source(document):
    return (SOURCE_TYPE, str(document.pk))


def _stock_error(error) -> OrderError:
    return OrderError(str(error))


def contact_address(contact) -> str:
    lines = [contact.address_line1, contact.address_line2]
    city = " ".join(part for part in (contact.postal_code, contact.city) if part)
    if contact.region:
        city = f"{city}, {contact.region}" if city else contact.region
    lines += [city, contact.country]
    return "\n".join(line for line in lines if line)


# --- numbering --------------------------------------------------------------


def sequence(kind) -> NumberSequence:
    found, _ = NumberSequence.objects.get_or_create(kind=kind, defaults={"prefix": _PREFIXES[kind]})
    return found


@transaction.atomic
def next_number(kind) -> str:
    """Take the next free number for this kind of document."""
    sequence(kind)
    seq = NumberSequence.objects.select_for_update().get(kind=kind)
    number = seq.next_number
    while Document.objects.filter(kind=kind, number=seq.format(number)).exists():
        number += 1  # someone lowered the next number; skip ones in use
    seq.next_number = number + 1
    seq.save()
    return seq.format(number)


# --- taxes and totals -------------------------------------------------------


def active_tax_rates() -> QuerySet:
    return TaxRate.objects.filter(is_active=True)


def default_tax_rates() -> QuerySet:
    return active_tax_rates().filter(is_default=True)


def compute_totals(lines, rates):
    """(subtotal, [(rate, amount)], total) for line dicts and TaxRate-like objects."""
    subtotal = ZERO
    for line in lines:
        subtotal += DocumentLine(
            quantity=Decimal(str(line["quantity"])),
            unit_price=Decimal(str(line["unit_price"])),
            discount_percent=Decimal(str(line.get("discount_percent") or 0)),
        ).compute_amount()
    taxes = [(rate, money(subtotal * rate.rate / Decimal("100"))) for rate in rates]
    return subtotal, taxes, subtotal + sum((amount for _, amount in taxes), ZERO)


def recalculate(document: Document) -> Document:
    subtotal = ZERO
    for line in document.lines.all():
        amount = line.compute_amount()
        if line.amount != amount:
            line.amount = amount
            line.save()
        subtotal += amount
    tax_total = ZERO
    for tax in document.taxes.all():
        amount = money(subtotal * tax.rate / Decimal("100"))
        if tax.amount != amount:
            tax.amount = amount
            tax.save()
        tax_total += amount
    document.subtotal = money(subtotal)
    document.tax_total = money(tax_total)
    document.total = money(subtotal + tax_total)
    document.save()
    return document


# --- lines ------------------------------------------------------------------


def product_choices() -> list[tuple[str, str]]:
    """Products to pick on a line, if Inventory is on."""
    if not inventory_on():
        return []
    return _stock().product_choices()


def fill_from_product(line: dict, kind) -> dict:
    """Fill a line's SKU, unit, description and price from its product."""
    line = dict(line)
    product_id = line.get("product_id")
    if not product_id or not inventory_on():
        line["product_id"] = product_id or None
        return line
    info = _stock().product_info(product_id)
    if info is None:
        raise OrderError("That product no longer exists.")
    line["sku"] = info.sku
    line["unit"] = line.get("unit") or info.unit
    if not line.get("description"):
        line["description"] = info.name
    if line.get("unit_price") in (None, ""):
        line["unit_price"] = info.cost_price if kind in PURCHASE_KINDS else info.sale_price
    return line


def _clean_line(line: dict, kind) -> dict:
    line = fill_from_product(line, kind)
    cleaned = {name: line.get(name) for name in LINE_FIELDS}
    cleaned["sku"] = cleaned["sku"] or ""
    cleaned["unit"] = cleaned["unit"] or ""
    cleaned["description"] = (cleaned["description"] or "").strip()
    quantity = cleaned["quantity"]
    cleaned["quantity"] = Decimal("1") if quantity in (None, "") else Decimal(str(quantity))
    cleaned["unit_price"] = Decimal(str(cleaned["unit_price"] or 0))
    cleaned["discount_percent"] = Decimal(str(cleaned["discount_percent"] or 0))
    if not cleaned["description"]:
        raise OrderError("Every line needs a description or a product.")
    return cleaned


def _replace_lines(document, lines):
    document.lines.all().delete()
    for position, line in enumerate(lines):
        row = DocumentLine(document=document, position=position, **_clean_line(line, document.kind))
        row.amount = row.compute_amount()
        try:
            row.full_clean(exclude=["document"])
        except ValidationError as error:
            raise OrderError(f"Line {position + 1}: {' '.join(error.messages)}") from error
        row.save()


def _replace_taxes(document, rates):
    """Store the taxes on the document. Plugins can change them first (hook
    "orders.document_taxes"), e.g. to split GST into CGST and SGST."""
    from core.hooks import TaxLine, pipe

    lines = [
        TaxLine(
            rate.name,
            rate.rate,
            # a TaxRate, or a tax kept from the document (or its source): its TaxRate
            rate if isinstance(rate, TaxRate) else getattr(rate, "tax_rate", None),
        )
        for rate in rates
    ]
    lines = pipe("orders.document_taxes", lines, document=document)
    document.taxes.all().delete()
    for position, line in enumerate(lines):
        DocumentTax.objects.create(
            document=document,
            tax_rate=line.tax_rate,
            name=line.name[:50],
            rate=line.rate,
            position=position,
        )


# --- create and edit --------------------------------------------------------


@transaction.atomic
def create_document(
    kind, *, contact, lines, taxes=None, user=None, source=None, **fields
) -> Document:
    """Make a document. `lines` are dicts with LINE_FIELDS; `taxes` are TaxRates
    (None means the default ones)."""
    if kind not in Kind.values:
        raise OrderError("Unknown kind of document.")
    if not lines:
        raise OrderError("Add at least one line.")
    document = Document(
        kind=kind,
        number=next_number(kind),
        status=FIRST_STATUS[kind],
        contact=contact,
        contact_name=contact.name,
        contact_address=contact_address(contact),
        currency=BusinessProfile.get().currency,
        source=source,
        created_by=user if getattr(user, "is_authenticated", False) else None,
        **fields,
    )
    try:
        document.full_clean(exclude=["number"])
    except ValidationError as error:
        raise OrderError("; ".join(error.messages)) from error
    document.save()
    _replace_lines(document, lines)
    _replace_taxes(document, default_tax_rates() if taxes is None else taxes)
    return recalculate(document)


def can_edit(document: Document) -> bool:
    if document.stock_applied or document.payments.exists():
        return False
    return {
        Kind.QUOTE: document.status in (Status.DRAFT, Status.SENT),
        Kind.ORDER: document.status == Status.OPEN,
        Kind.INVOICE: document.status == Status.DRAFT,
        Kind.PURCHASE_ORDER: document.status in (Status.DRAFT, Status.ORDERED),
        Kind.BILL: document.status == Status.DRAFT,
    }[document.kind]


@transaction.atomic
def update_document(document: Document, *, lines, taxes, contact=None, **fields) -> Document:
    document = Document.objects.select_for_update().get(pk=document.pk)
    if not can_edit(document):
        raise OrderError(f"{document} can't be changed any more.")
    if not lines:
        raise OrderError("Add at least one line.")
    if contact is not None and contact != document.contact:
        document.contact = contact
        document.contact_name = contact.name
        document.contact_address = contact_address(contact)
    for name, value in fields.items():
        setattr(document, name, value)
    document.save()
    _replace_lines(document, lines)
    _replace_taxes(document, taxes)
    return recalculate(document)


# --- the flow ---------------------------------------------------------------


def actions(document: Document) -> list[Action]:
    """What can be done next, in the order the buttons appear."""
    kind, status = document.kind, document.status
    found = []
    if kind == Kind.QUOTE:
        if status == Status.DRAFT:
            found.append(Action("send", "Mark as sent"))
        if status in (Status.DRAFT, Status.SENT):
            found += [Action("accept", "Accepted"), Action("decline", "Declined")]
    elif kind == Kind.ORDER and status == Status.OPEN:
        found.append(
            Action("fulfil", "Mark fulfilled" + (" (takes stock out)" if inventory_on() else ""))
        )
    elif kind in PAYABLE_KINDS and status == Status.DRAFT:
        found.append(Action("issue", "Issue" if kind == Kind.INVOICE else "Record bill"))
    elif kind == Kind.PURCHASE_ORDER:
        if status == Status.DRAFT:
            found.append(Action("send", "Mark as ordered"))
        if status in (Status.ORDERED, Status.PARTIAL):
            found.append(Action("receive", "Receive goods"))
    for target in CONVERSIONS.get(kind, ()):
        if status not in (Status.DECLINED, Status.CANCELLED, Status.VOID) and not _converted(
            document, target
        ):
            found.append(Action("convert", f"Make {Kind(target).label.lower()}", target))
    if document.is_payable and status == Status.ISSUED and document.balance > 0:
        found.append(Action("pay", "Record payment"))
    if (
        kind in (Kind.ORDER, Kind.PURCHASE_ORDER)
        and status
        in (
            Status.OPEN,
            Status.DRAFT,
            Status.ORDERED,
        )
        and not document.stock_applied
        and not _has_receipts(document)
    ):
        found.append(Action("cancel", "Cancel"))
    if document.is_payable and status == Status.ISSUED and document.amount_paid == 0:
        found.append(Action("void", "Void"))
    return found


def allowed(document, name) -> bool:
    return any(action.name == name for action in actions(document))


def _require(document, name):
    if not allowed(document, name):
        raise OrderError(f"That can't be done to {document} now.")


def _converted(document, target) -> bool:
    return (
        document.derived.filter(kind=target)
        .exclude(status__in=(Status.CANCELLED, Status.VOID))
        .exists()
    )


def _has_receipts(document) -> bool:
    return document.lines.filter(quantity_received__gt=0).exists()


def _locked(document) -> Document:
    return Document.objects.select_for_update().get(pk=document.pk)


def _set_status(document, status) -> Document:
    document.status = status
    document.save()
    return document


@transaction.atomic
def mark_sent(document):
    document = _locked(document)
    _require(document, "send")
    return _set_status(
        document, Status.ORDERED if document.kind == Kind.PURCHASE_ORDER else Status.SENT
    )


@transaction.atomic
def accept(document):
    document = _locked(document)
    _require(document, "accept")
    return _set_status(document, Status.ACCEPTED)


@transaction.atomic
def decline(document):
    document = _locked(document)
    _require(document, "decline")
    return _set_status(document, Status.DECLINED)


@transaction.atomic
def convert(document, target, *, user=None) -> Document:
    """Copy a document into the next kind: quote → order or invoice, order →
    invoice, purchase order → bill."""
    document = _locked(document)
    if not any(a.name == "convert" and a.target == target for a in actions(document)):
        raise OrderError(f"{document} can't be made into a {Kind(target).label.lower()}.")
    lines = [{name: getattr(line, name) for name in LINE_FIELDS} for line in document.lines.all()]
    if document.kind == Kind.PURCHASE_ORDER:
        # Bill what has arrived; if nothing has yet, the whole order.
        received = [line.quantity_received for line in document.lines.all()]
        if any(received):
            lines = [
                {**line, "quantity": qty}
                for line, qty in zip(lines, received, strict=True)
                if qty > 0
            ]
    rates = list(document.taxes.all())
    made = create_document(
        target,
        contact=document.contact,
        lines=lines,
        taxes=rates,
        user=user,
        source=document,
        reference=document.reference,
        notes=document.notes,
        terms=document.terms,
    )
    if document.kind == Kind.QUOTE and document.status != Status.ACCEPTED:
        _set_status(document, Status.ACCEPTED)
    return made


@transaction.atomic
def fulfil(document):
    """A sales order has gone out: take its stock out."""
    document = _locked(document)
    _require(document, "fulfil")
    if inventory_on():
        try:
            _stock().issue_lines(
                _stock_lines(document), reference=document.number, source=_source(document)
            )
        except _stock().StockError as error:
            raise _stock_error(error) from error
        document.stock_applied = True
    return _set_status(document, Status.FULFILLED)


def _source_took_stock(document) -> bool:
    return bool(document.source_id and document.source.stock_applied)


@transaction.atomic
def issue(document):
    """Issue an invoice, or record a bill. Moves stock unless an earlier
    document (a fulfilled order, a purchase order) already did."""
    document = _locked(document)
    _require(document, "issue")
    from_purchase_order = document.kind == Kind.BILL and document.source_id is not None
    if inventory_on() and not _source_took_stock(document) and not from_purchase_order:
        stock = _stock()
        try:
            if document.kind == Kind.INVOICE:
                stock.issue_lines(
                    _stock_lines(document), reference=document.number, source=_source(document)
                )
            else:
                stock.receive_lines(
                    _stock_lines(document), reference=document.number, source=_source(document)
                )
        except stock.StockError as error:
            raise _stock_error(error) from error
        document.stock_applied = True
    if document.kind == Kind.INVOICE and not document.due_date:
        document.due_date = document.issue_date
    return _set_status(document, Status.ISSUED)


@transaction.atomic
def receive(document, quantities: dict, *, location=None) -> Document:
    """Goods arrived for a purchase order. `quantities` maps line id → amount
    received now; stock goes into `location` (or the default one)."""
    document = _locked(document)
    _require(document, "receive")
    arrived = []
    for line in document.lines.all():
        quantity = Decimal(str(quantities.get(str(line.pk)) or 0))
        if quantity < 0:
            raise OrderError("Received amounts can't be negative.")
        if quantity == 0:
            continue
        if quantity > line.quantity_outstanding:
            raise OrderError(
                f"{line.description}: only {line.quantity_outstanding.normalize():f} still to come."
            )
        line.quantity_received += quantity
        line.save()
        arrived.append({"product_id": line.product_id, "quantity": quantity})
    if not arrived:
        raise OrderError("Enter what arrived.")
    if inventory_on():
        _stock().receive_lines(
            arrived, reference=document.number, source=_source(document), location=location
        )
        document.stock_applied = True
    complete = all(line.quantity_outstanding == 0 for line in document.lines.all())
    return _set_status(document, Status.RECEIVED if complete else Status.PARTIAL)


@transaction.atomic
def cancel(document):
    document = _locked(document)
    _require(document, "cancel")
    return _set_status(document, Status.CANCELLED)


@transaction.atomic
def void(document):
    """Void an issued invoice or bill with no payments. Stock it moved goes back."""
    document = _locked(document)
    _require(document, "void")
    if document.stock_applied and inventory_on():
        stock = _stock()
        lines, reference = _stock_lines(document), f"{document.number} void"
        try:
            if document.kind == Kind.INVOICE:
                stock.receive_lines(
                    lines, reference=reference, source=_source(document), kind=stock.Kind.RETURN
                )
            else:
                stock.issue_lines(
                    lines, reference=reference, source=_source(document), kind=stock.Kind.RETURN
                )
        except stock.StockError as error:
            raise _stock_error(error) from error
        document.stock_applied = False
    return _set_status(document, Status.VOID)


def can_delete(document) -> bool:
    return (
        can_edit(document)
        and document.status in (Status.DRAFT, Status.OPEN, Status.SENT, Status.ORDERED)
        and not document.derived.exists()
        and not _has_receipts(document)
    )


@transaction.atomic
def delete_document(document) -> None:
    document = _locked(document)
    if not can_delete(document):
        raise OrderError(f"{document} can't be deleted. Cancel or void it instead.")
    document.delete()


# --- payments ---------------------------------------------------------------


def _update_paid(document):
    paid = document.payments.aggregate(total=Sum("amount"))["total"] or ZERO
    document.amount_paid = money(paid)
    document.save()


@transaction.atomic
def record_payment(
    document, *, amount, date=None, method=Payment.Method.BANK, reference="", note=""
) -> Payment:
    document = _locked(document)
    _require(document, "pay")
    amount = money(amount)
    if amount <= 0:
        raise OrderError("The amount must be more than zero.")
    if amount > document.balance:
        raise OrderError(f"That's more than the {document.balance} still owed.")
    payment = Payment.objects.create(
        document=document,
        amount=amount,
        date=date or timezone.localdate(),
        method=method,
        reference=reference,
        note=note,
    )
    _update_paid(document)
    return payment


@transaction.atomic
def delete_payment(payment: Payment) -> None:
    document = _locked(payment.document)
    if document.status == Status.VOID:
        raise OrderError("This document is void.")
    payment.delete()
    _update_paid(document)


# --- finding documents ------------------------------------------------------


def get_document(document_id) -> Document | None:
    try:
        return Document.objects.filter(pk=document_id).first()
    except (ValidationError, ValueError, TypeError):
        return None


def documents(kind="", *, status="", query="", contact_id=None) -> QuerySet:
    found = Document.objects.all()
    if kind in Kind.values:
        found = found.filter(kind=kind)
    if status == "unpaid":
        found = found.filter(kind__in=PAYABLE_KINDS, status=Status.ISSUED).exclude(
            amount_paid__gte=F("total")
        )
    elif status == "overdue":
        found = documents(kind, status="unpaid").filter(due_date__lt=timezone.localdate())
    elif status in Status.values:
        found = found.filter(status=status)
    query = query.strip()
    if query:
        found = found.filter(
            Q(number__icontains=query)
            | Q(contact_name__icontains=query)
            | Q(reference__icontains=query)
        )
    if contact_id:
        found = found.filter(contact_id=contact_id)
    return found


def unpaid_summary(kind=Kind.INVOICE) -> dict:
    return unpaid_summaries()[kind]


def unpaid_summaries() -> dict:
    """{kind: {"count", "owed", "overdue"}} for invoices and bills, in one query."""
    today = timezone.localdate()
    numbers = {}
    for kind in PAYABLE_KINDS:
        this = Q(kind=kind)
        numbers[f"{kind}_count"] = Count("pk", filter=this)
        numbers[f"{kind}_owed"] = Sum(F("total") - F("amount_paid"), filter=this)
        numbers[f"{kind}_overdue"] = Count("pk", filter=this & Q(due_date__lt=today))
    found = documents(status="unpaid").aggregate(**numbers)
    return {
        kind: {
            "count": found[f"{kind}_count"],
            "owed": found[f"{kind}_owed"] or ZERO,
            "overdue": found[f"{kind}_overdue"],
        }
        for kind in PAYABLE_KINDS
    }


def documents_for_contact(contact_id) -> QuerySet:
    return documents(contact_id=contact_id)


# --- for other modules ------------------------------------------------------


def create_quote(contact_id, lines, *, user=None, **fields) -> Document:
    """Make a draft quote for a contact. Used by CRM for won deals."""
    contact = contacts.get_contact(contact_id)
    if contact is None:
        raise OrderError("That contact no longer exists.")
    return create_document(Kind.QUOTE, contact=contact, lines=lines, user=user, **fields)


def ensure_tax_rate(name: str, rate) -> tuple[TaxRate, bool]:
    """The tax rate with this name, made if missing: (rate, created). Used by
    plugins that set up a country's standard rates."""
    found = TaxRate.objects.filter(name__iexact=name).first()
    if found is not None:
        return found, False
    return TaxRate.objects.create(name=name, rate=Decimal(rate)), True


def create_invoice(contact_id, lines, *, user=None, **fields) -> Document:
    """Make a draft invoice for a contact. Used by Projects for billable time."""
    contact = contacts.get_contact(contact_id)
    if contact is None:
        raise OrderError("That contact no longer exists.")
    return create_document(Kind.INVOICE, contact=contact, lines=lines, user=user, **fields)


def summary(document_id) -> dict | None:
    """A plain description of a document, for links from other modules."""
    document = get_document(document_id)
    if document is None:
        return None
    return {
        "id": document.pk,
        "label": str(document),
        "status": document.status_label,
        "total": document.total,
        "currency": document.currency,
        "url": document.get_absolute_url(),
    }


# --- dashboard ----------------------------------------------------------------


def _month_starts(count: int, today) -> list:
    starts, year, month = [], today.year, today.month
    for _ in range(count):
        starts.append(today.replace(year=year, month=month, day=1))
        year, month = (year - 1, 12) if month == 1 else (year, month - 1)
    return list(reversed(starts))


def dashboard(months: int = 6) -> dict:
    """Numbers for the dashboard: how many documents sit at each step of the
    sales and purchase flow, invoiced per month, and the biggest customers.
    A handful of queries, whatever the number of months."""
    today = timezone.localdate()
    issued = Document.objects.filter(kind=Kind.INVOICE, status=Status.ISSUED)
    starts = _month_starts(months, today)
    year_start = today.replace(month=1, day=1)
    sums = {"year": Sum("total", filter=Q(issue_date__gte=year_start))}
    for i, start in enumerate(starts):
        month = Q(issue_date__gte=start)
        if i + 1 < len(starts):
            month &= Q(issue_date__lt=starts[i + 1])
        sums[f"m{i}"] = Sum("total", filter=month)
    totals = issued.aggregate(**sums)
    by_month = [
        {"label": start.strftime("%b"), "total": totals[f"m{i}"] or ZERO}
        for i, start in enumerate(starts)
    ]
    steps = Document.objects.aggregate(
        quotes=Count("pk", filter=Q(kind=Kind.QUOTE, status__in=[Status.DRAFT, Status.SENT])),
        orders=Count("pk", filter=Q(kind=Kind.ORDER, status=Status.OPEN)),
        purchase_orders=Count(
            "pk",
            filter=Q(kind=Kind.PURCHASE_ORDER, status__in=[Status.ORDERED, Status.PARTIAL]),
        ),
    )
    top = (
        issued.filter(issue_date__gte=year_start)
        .values("contact_name")
        .annotate(total=Sum("total"))
        .order_by("-total")[:5]
    )
    unpaid = unpaid_summaries()
    return {
        **steps,
        "invoices_unpaid": unpaid[Kind.INVOICE]["count"],
        "owed": unpaid[Kind.INVOICE]["owed"],
        "overdue": unpaid[Kind.INVOICE]["overdue"],
        "paid_this_month": Payment.objects.filter(
            document__kind=Kind.INVOICE, date__gte=today.replace(day=1)
        ).aggregate(t=Sum("amount"))["t"]
        or ZERO,
        "bills_unpaid": unpaid[Kind.BILL]["count"],
        "by_month": by_month,
        "month_max": max((m["total"] for m in by_month), default=ZERO),
        "top_customers": list(top),
        "year_total": totals["year"] or ZERO,
    }


def lifecycle(document) -> list[dict]:
    """The steps a document's family goes through, for the flow chart on its
    page: quote → sales order → invoice → paid, or purchase order → goods
    received → bill → paid. Each step: label, icon, state ("done", "current",
    "todo" or "skipped") and the document at that step, if any."""
    family, seen = [], set()

    def add(doc):
        if doc is None or doc.pk in seen:
            return
        seen.add(doc.pk)
        family.append(doc)
        add(doc.source)
        for child in doc.derived.all():
            add(child)

    add(document)
    live = [d for d in family if d.status not in (Status.VOID, Status.CANCELLED, Status.DECLINED)]
    by_kind = {}
    for doc in sorted(live, key=lambda d: d.created_at):
        by_kind.setdefault(doc.kind, doc)
    by_kind[document.kind] = document

    if document.kind in SALES_KINDS:
        steps = [
            ("Quote", "file-text", Kind.QUOTE),
            ("Sales order", "package-check", Kind.ORDER),
            ("Invoice", "receipt", Kind.INVOICE),
        ]
        paid_doc = by_kind.get(Kind.INVOICE)
    else:
        steps = [("Purchase order", "truck", Kind.PURCHASE_ORDER)]
        steps.append(("Goods received", "package-plus", "received"))
        steps.append(("Bill", "banknote", Kind.BILL))
        paid_doc = by_kind.get(Kind.BILL)

    order = [kind for _, _, kind in steps]
    current_at = order.index(document.kind)
    result = []
    for position, (label, icon, kind) in enumerate(steps):
        if kind == "received":
            po = by_kind.get(Kind.PURCHASE_ORDER)
            arrived = bool(po and po.status in (Status.RECEIVED, Status.PARTIAL))
            done = arrived or Kind.BILL in by_kind
            state = "done" if done else "todo"
            result.append({"label": label, "icon": icon, "state": state, "document": None})
            continue
        doc = by_kind.get(kind)
        if kind == document.kind:
            state = "current"
        elif doc is not None:
            state = "done"
        else:
            state = "skipped" if position < current_at else "todo"
        result.append({"label": label, "icon": icon, "state": state, "document": doc})
    paid = bool(paid_doc and paid_doc.payment_state == "paid")
    part = bool(paid_doc and paid_doc.payment_state == "partly paid")
    result.append(
        {
            "label": "Paid" if not part else "Partly paid",
            "icon": "circle-dollar-sign",
            "state": "done" if paid else ("current" if part else "todo"),
            "document": None,
        }
    )
    return result


# --- reports ------------------------------------------------------------------


def _month_key(day):
    return day.replace(day=1)


def month_totals(start, end) -> dict:
    """{"invoice": {first of the month: total before tax}, "bill": {…}} for
    the issued invoices and recorded bills dated from `start` up to, not
    including, `end`. One query, for the dashboard's overview."""
    rows = (
        Document.objects.filter(
            kind__in=(Kind.INVOICE, Kind.BILL),
            status=Status.ISSUED,
            issue_date__gte=start,
            issue_date__lt=end,
        )
        .annotate(month=TruncMonth("issue_date"))
        .values("kind", "month")
        .annotate(total=Sum("subtotal"))
    )
    found = {Kind.INVOICE.value: {}, Kind.BILL.value: {}}
    for row in rows:
        found[row["kind"]][_month_key(row["month"])] = row["total"] or ZERO
    return found


def report(kind, start, end) -> dict:
    """Issued invoices (kind=invoice) or recorded bills (kind=bill) dated
    from `start` up to, not including, `end`: totals, per month, per contact
    and per product, and the payments in the same period."""
    found = Document.objects.filter(
        kind=kind, status=Status.ISSUED, issue_date__gte=start, issue_date__lt=end
    )
    # Totals, the count and the months from one pass over the documents.
    totals = {"subtotal": ZERO, "tax": ZERO, "total": ZERO, "paid": ZERO}
    months, count = {}, 0
    rows = found.values_list("issue_date", "subtotal", "tax_total", "total", "amount_paid")
    for issue_date, subtotal, tax, total, paid in rows:
        count += 1
        totals["subtotal"] += subtotal
        totals["tax"] += tax
        totals["total"] += total
        totals["paid"] += paid
        key = _month_key(issue_date)
        months[key] = months.get(key, ZERO) + total
    by_contact = list(
        found.values("contact_name")
        .annotate(total=Sum("total"), count=Count("id"))
        .order_by("-total")[:10]
    )
    by_product = list(
        DocumentLine.objects.filter(document__in=found)
        .values("sku", "description")
        .annotate(quantity=Sum("quantity"), amount=Sum("amount"))
        .order_by("-amount")[:10]
    )
    payments = Payment.objects.filter(document__kind=kind, date__gte=start, date__lt=end)
    return {
        "count": count,
        "subtotal": totals["subtotal"],
        "tax": totals["tax"],
        "total": totals["total"],
        "outstanding": totals["total"] - totals["paid"],
        "months": [{"month": k, "total": v} for k, v in sorted(months.items())],
        "by_contact": by_contact,
        "by_product": by_product,
        "payments": payments.aggregate(t=Sum("amount"))["t"] or ZERO,
    }
