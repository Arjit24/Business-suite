"""The way to work with quotes, orders, invoices, purchase orders and bills.

Other modules (CRM) use these functions, never `modules.orders.models`.

Stock: when Inventory is on, a sale's goods leave once, when its order is
fulfilled or its invoice issued, whichever comes first (`_still_to_take` looks
at the whole sale). Stock arrives when a purchase order is received, or when a
bill is recorded that didn't come from a purchase order. A credit note puts the
goods back if they came back. Voiding undoes what the document moved. Orders
only reaches Inventory through `modules.inventory.services`.

Numbers: quotes and orders get theirs when made; invoices and credit notes when
issued, so deleting a draft leaves no gap (`NUMBERED_ON_ISSUE`).

Taxes are per line: `modules.orders.taxes`.
"""

from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Case, Count, F, Q, QuerySet, Sum, When
from django.db.models.functions import TruncMonth
from django.utils import timezone

from contacts import services as contacts
from core import modules
from core.models import BusinessProfile
from modules.orders import taxes as line_taxes
from modules.orders.models import DEFAULT_PREFIXES as _PREFIXES
from modules.orders.models import (
    FIRST_STATUS,
    ISSUED_KINDS,
    NUMBERED_ON_ISSUE,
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
    Kind.INVOICE: (Kind.CREDIT_NOTE,),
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
NOT_LIVE = (Status.CANCELLED, Status.VOID, Status.DECLINED)
# Credit notes take off what invoices add.
SIGNED_TOTAL = Case(When(kind=Kind.CREDIT_NOTE, then=-F("total")), default=F("total"))
SIGNED_SUBTOTAL = Case(When(kind=Kind.CREDIT_NOTE, then=-F("subtotal")), default=F("subtotal"))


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


def _by_product(lines) -> dict:
    found = {}
    for line in lines:
        found[line["product_id"]] = found.get(line["product_id"], ZERO) + line["quantity"]
    return found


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


def compute_totals(lines, rates, document=None):
    """(subtotal, [TaxLine], total) for line dicts not saved yet; `rates` are the
    document's taxes, for lines without their own. With a `document` (it can be
    unsaved) plugins split the taxes as they will when it's saved."""
    amounts = []
    for line in line_taxes.fill(lines, rates):
        amount = DocumentLine(
            quantity=Decimal(str(line["quantity"])),
            unit_price=Decimal(str(line["unit_price"] or 0)),
            discount_percent=Decimal(str(line.get("discount_percent") or 0)),
        ).compute_amount()
        amounts.append((amount, line["taxes"]))
    found = line_taxes.work_out(document, amounts)
    subtotal = sum((amount for amount, _ in amounts), ZERO)
    return subtotal, found, subtotal + sum((tax.amount for tax in found), ZERO)


def _store_totals(document: Document) -> Document:
    """Work out the document's taxes and totals from its lines, and save them."""
    lines = list(document.lines.all())
    found = line_taxes.work_out(document, [(line.amount, line.taxes) for line in lines])
    document.taxes.all().delete()
    for position, tax in enumerate(found):
        DocumentTax.objects.create(
            document=document,
            tax_rate=tax.tax_rate,
            name=tax.name[:50],
            rate=tax.rate,
            base=money(tax.base),
            amount=tax.amount,
            position=position,
        )
    document.subtotal = money(sum((line.amount for line in lines), ZERO))
    document.tax_total = money(sum((tax.amount for tax in found), ZERO))
    document.total = document.subtotal + document.tax_total
    document.save()
    return document


# --- lines ------------------------------------------------------------------


def has_products() -> bool:
    """Whether there are products to pick on a line."""
    return inventory_on() and _stock().has_products()


def product_labels(product_ids) -> dict[str, str]:
    """{id: "SKU · name"} for products already picked."""
    return _stock().product_labels(product_ids) if inventory_on() else {}


def find_product(text: str):
    """The id of the product typed on a line (SKU, code or name), or None."""
    found = _stock().find_product(text) if inventory_on() else None
    return found.pk if found else None


def search_products(query: str, kind, limit: int = 20) -> list[dict]:
    """Products to pick on a line, best match first: id, label, name, price
    (cost price on purchases), unit and stock on hand."""
    if not inventory_on():
        return []
    exact = query.strip().casefold()
    found = list(_stock().search_products(query).order_by("name")[: limit * 3])
    found.sort(
        key=lambda p: (
            exact not in (p.sku.casefold(), p.alt_code.casefold()),
            not p.sku.casefold().startswith(exact) and not p.name.casefold().startswith(exact),
        )
    )
    return [
        {
            "id": str(p.pk),
            "label": str(p),
            "name": p.name,
            "price": str(p.cost_price if kind in PURCHASE_KINDS else p.sale_price),
            "unit": p.unit,
            "on_hand": f"{p.on_hand.normalize():f}" if p.track_stock else "",
        }
        for p in found[:limit]
    ]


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
    cleaned = {name: line.get(name) for name in (*LINE_FIELDS, "taxes", "from_line")}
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


def _link_to_source(document, lines: list[dict]) -> None:
    """Lines of a bill or credit note added by hand belong to the line of the
    purchase order or invoice with the same product. A credit note can only take
    back products that were on its invoice."""
    if document.source_id is None:
        return
    sources = list(document.source.lines.all())
    known = {line.pk for line in sources}
    products = {}
    for line in sources:
        if line.product_id:
            products.setdefault(str(line.product_id), line.pk)
    for line in lines:
        if line["from_line"] and as_uuid(line["from_line"]) not in known:
            line["from_line"] = None
        if line["from_line"] or not line["product_id"]:
            continue
        line["from_line"] = products.get(str(line["product_id"]))
        if line["from_line"] is None and document.kind == Kind.CREDIT_NOTE:
            raise OrderError(f"{line['description']} isn't on {document.source}.")


def as_uuid(value) -> UUID | None:
    try:
        return UUID(str(value))
    except ValueError:
        return None


def _store_lines(document, lines, rates) -> Document:
    """Replace the document's lines, and work out its taxes and totals. `rates`
    are the taxes for lines without their own."""
    document.lines.all().delete()
    cleaned = [_clean_line(line, document.kind) for line in lines]
    _link_to_source(document, cleaned)
    for position, line in enumerate(line_taxes.fill(cleaned, rates)):
        row = DocumentLine(document=document, position=position, **line)
        row.amount = row.compute_amount()
        try:
            row.full_clean(exclude=["document"])
        except ValidationError as error:
            raise OrderError(f"Line {position + 1}: {' '.join(error.messages)}") from error
        row.save()
    return _store_totals(document)


# --- create and edit --------------------------------------------------------


@transaction.atomic
def create_document(
    kind, *, contact, lines, taxes=None, user=None, source=None, **fields
) -> Document:
    """Make a document. `lines` are dicts with LINE_FIELDS, and "taxes" where a
    line has its own; `taxes` are the TaxRates for the rest (None means the
    default ones)."""
    if kind not in Kind.values:
        raise OrderError("Unknown kind of document.")
    if kind == Kind.CREDIT_NOTE and (source is None or source.kind != Kind.INVOICE):
        raise OrderError("A credit note is made from an invoice.")
    if not lines:
        raise OrderError("Add at least one line.")
    document = Document(
        kind=kind,
        number="" if kind in NUMBERED_ON_ISSUE else next_number(kind),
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
    return _store_lines(document, lines, default_tax_rates() if taxes is None else taxes)


def can_edit(document: Document) -> bool:
    if document.stock_applied or document.payments.exists():
        return False
    if document.kind == Kind.PURCHASE_ORDER and _live(document, Kind.BILL):
        return False  # its bills count what they billed by its lines
    return {
        Kind.QUOTE: document.status in (Status.DRAFT, Status.SENT),
        Kind.ORDER: document.status == Status.OPEN,
        Kind.INVOICE: document.status == Status.DRAFT,
        Kind.CREDIT_NOTE: document.status == Status.DRAFT,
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
    if document.kind == Kind.CREDIT_NOTE:
        contact = None  # always the invoice's
    if contact is not None and contact != document.contact:
        document.contact = contact
        document.contact_name = contact.name
        document.contact_address = contact_address(contact)
    for name, value in fields.items():
        setattr(document, name, value)
    document.save()
    return _store_lines(document, lines, taxes)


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
        takes_stock = inventory_on() and bool(_still_to_take(document))
        found.append(
            Action("fulfil", "Mark fulfilled" + (" (takes stock out)" if takes_stock else ""))
        )
    elif kind in ISSUED_KINDS and status == Status.DRAFT:
        found.append(Action("issue", "Record bill" if kind == Kind.BILL else "Issue"))
    elif kind == Kind.PURCHASE_ORDER:
        if status == Status.DRAFT:
            found.append(Action("send", "Mark as ordered"))
        if status in (Status.ORDERED, Status.PARTIAL):
            found.append(Action("receive", "Receive goods"))
    for target in CONVERSIONS.get(kind, ()):
        if status not in NOT_LIVE and _can_make(document, target):
            found.append(Action("convert", f"Make {Kind(target).label.lower()}", target))
    if document.is_payable and status == Status.ISSUED and document.balance > 0:
        found.append(Action("pay", "Record refund" if document.is_credit else "Record payment"))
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
        and not (kind == Kind.PURCHASE_ORDER and _live(document, Kind.BILL))
    ):
        found.append(Action("cancel", "Cancel"))
    if (
        document.is_payable
        and status == Status.ISSUED
        and document.amount_paid == 0
        and not (kind == Kind.INVOICE and _live(document, Kind.CREDIT_NOTE, Status.ISSUED))
    ):
        found.append(Action("void", "Void"))
    return found


def allowed(document, name) -> bool:
    return any(action.name == name for action in actions(document))


def _require(document, name):
    if not allowed(document, name):
        raise OrderError(f"That can't be done to {document} now.")


def _live(document, kind, status="") -> list[Document]:
    """The documents of this kind made from this one that still count. Uses the
    prefetched ones when there are any."""
    return [
        made
        for made in document.derived.all()
        if made.kind == kind and made.status not in NOT_LIVE and status in ("", made.status)
    ]


def _can_make(document, target) -> bool:
    if target == Kind.BILL:
        return bool(_to_bill(document))
    if target == Kind.CREDIT_NOTE:
        return document.status == Status.ISSUED and bool(_to_credit(document))
    if _live(document, target):
        return False
    if document.kind == Kind.QUOTE:
        # Either an order or an invoice: the order is invoiced in its turn.
        return not _live(document, Kind.ORDER) and not _live(document, Kind.INVOICE)
    # An order whose quote was invoiced directly has been billed.
    return document.source_id is None or not _live(document.source, Kind.INVOICE)


def _copied(document, target, *, status="") -> dict:
    """{line id: quantity} of this document's lines already on the documents of
    kind `target` made from it."""
    made = [d.pk for d in _live(document, target, status)]
    if not made:
        return {}
    rows = DocumentLine.objects.filter(document__in=made, from_line__isnull=False)
    return dict(rows.values_list("from_line").annotate(total=Sum("quantity")).order_by())


def _to_bill(order) -> list[tuple[DocumentLine, Decimal]]:
    """(line, quantity) of a purchase order still to bill: what has arrived and
    isn't on a bill yet; before anything arrives, everything ordered."""
    lines = list(order.lines.all())
    arrived = any(line.quantity_received for line in lines)
    billed = _copied(order, Kind.BILL)
    left = [
        (
            line,
            (line.quantity_received if arrived else line.quantity) - billed.get(line.pk, ZERO),
        )
        for line in lines
    ]
    return [(line, quantity) for line, quantity in left if quantity > 0]


def _to_credit(invoice) -> list[tuple[DocumentLine, Decimal]]:
    """(line, quantity) of an invoice not on a credit note yet."""
    credited = _copied(invoice, Kind.CREDIT_NOTE)
    left = [(line, line.quantity - credited.get(line.pk, ZERO)) for line in invoice.lines.all()]
    return [(line, quantity) for line, quantity in left if quantity > 0]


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
    invoice, invoice → credit note, purchase order → bill. A bill takes what has
    arrived and isn't billed yet, a credit note what isn't credited yet."""
    document = _locked(document)
    if not any(a.name == "convert" and a.target == target for a in actions(document)):
        name = Kind(target).label.lower()
        an = "an" if name[0] in "aeiou" else "a"
        raise OrderError(f"{document} can't be made into {an} {name}.")
    if target == Kind.BILL:
        chosen = _to_bill(document)
    elif target == Kind.CREDIT_NOTE:
        chosen = _to_credit(document)
    else:
        chosen = [(line, line.quantity) for line in document.lines.all()]
    lines = [
        {
            **{name: getattr(line, name) for name in LINE_FIELDS},
            "quantity": quantity,
            "taxes": line.taxes,
            "from_line": line.pk,
        }
        for line, quantity in chosen
    ]
    # An invoice's terms and notes are about paying it: a credit note has its own.
    words = {} if target == Kind.CREDIT_NOTE else {"notes": document.notes, "terms": document.terms}
    made = create_document(
        target,
        contact=document.contact,
        lines=lines,
        taxes=[],
        user=user,
        source=document,
        reference=document.reference,
        **words,
    )
    if document.kind == Kind.QUOTE and document.status != Status.ACCEPTED:
        _set_status(document, Status.ACCEPTED)
    return made


# --- stock for a sale ---------------------------------------------------------


def _first_id(document):
    """The first document of a sale: the quote, or the order, or the invoice itself."""
    found, source_id = document.pk, document.source_id
    while source_id is not None:
        found = source_id
        source_id = (
            Document.objects.filter(pk=source_id).values_list("source_id", flat=True).first()
        )
    return found


def _lock_sale(document) -> Document:
    """Lock a whole sale (by its first document), then the document: its order and
    its invoice can't both take the goods at the same moment."""
    list(Document.objects.select_for_update().filter(pk=_first_id(document)).values_list("pk"))
    return _locked(document)


def _rest_of_sale(document) -> list[Document]:
    """The other quotes, orders and invoices of the sale, void ones too (their
    goods may still be out under a fulfilled order)."""
    found, level = [], [_first_id(document)]
    found += Document.objects.filter(pk__in=level)
    while level:
        made = list(
            Document.objects.filter(source_id__in=level, kind__in=(Kind.ORDER, Kind.INVOICE))
        )
        found += made
        level = [d.pk for d in made]
    return [d for d in found if d.pk != document.pk]


def _taken_out(documents) -> dict:
    """{product id: quantity} these documents have taken out of stock."""
    moved = _stock().moved(SOURCE_TYPE, [d.pk for d in documents]) if documents else {}
    return {product: -quantity for product, quantity in moved.items()}


def _still_to_take(document) -> list[dict]:
    """What an order or invoice takes out: its products, less what the rest of
    its sale took already."""
    wanted = _by_product(_stock_lines(document))
    if not wanted:
        return []
    taken = _taken_out(_rest_of_sale(document))
    left = {product: q - max(taken.get(product, ZERO), ZERO) for product, q in wanted.items()}
    return [{"product_id": product, "quantity": q} for product, q in left.items() if q > 0]


def _to_put_back(document) -> list[dict]:
    """What voiding an invoice puts back: what it took, except goods that are gone
    because the sale's order was fulfilled."""
    own, rest = _taken_out([document]), _rest_of_sale(document)
    others, gone = _taken_out(rest), {}
    for other in rest:
        if other.status in (Status.FULFILLED, Status.ISSUED):
            for product, quantity in _by_product(_stock_lines(other)).items():
                gone[product] = max(gone.get(product, ZERO), quantity)
    back = {
        product: min(out, out + others.get(product, ZERO) - gone.get(product, ZERO))
        for product, out in own.items()
    }
    return [{"product_id": product, "quantity": q} for product, q in back.items() if q > 0]


def _move(document, lines, *, into: bool, back=False, reference="") -> None:
    """Put lines in stock (or take them out), as this document's movement."""
    if not lines:
        return
    stock = _stock()
    kind = {"kind": stock.Kind.RETURN} if back else {}
    move = stock.receive_lines if into else stock.issue_lines
    try:
        move(lines, reference=reference or document.number, source=_source(document), **kind)
    except stock.StockError as error:
        raise _stock_error(error) from error


@transaction.atomic
def fulfil(document):
    """A sales order has gone out: take its stock out, unless its invoice did."""
    document = _lock_sale(document)
    _require(document, "fulfil")
    if inventory_on():
        lines = _still_to_take(document)
        _move(document, lines, into=False)
        document.stock_applied = bool(lines) or not _stock_lines(document)
    return _set_status(document, Status.FULFILLED)


def _keep_costs(document) -> None:
    """Note what each product kept in stock cost, for the cost of goods sold: on an
    invoice its cost price now, on a bill what was paid, on a credit note what the
    invoice said."""
    lines = [line for line in document.lines.all() if line.product_id]
    costs = _stock().unit_costs({line.product_id for line in lines}) if inventory_on() else {}
    if document.kind == Kind.CREDIT_NOTE:
        sold = dict(document.source.lines.values_list("pk", "unit_cost"))
    for line in lines:
        cost = costs.get(line.product_id)
        if document.kind == Kind.CREDIT_NOTE and sold.get(line.from_line) is not None:
            cost = sold[line.from_line]
        elif document.kind == Kind.BILL and cost is not None:
            cost = money(line.amount / line.quantity)
        if cost is not None:
            line.unit_cost = cost
            line.save(update_fields=["unit_cost", "updated_at"])


@transaction.atomic
def issue(document):
    """Issue an invoice or credit note, or record a bill: it gets its number (if
    it's numbered on issue) and moves stock, unless an earlier document already
    did (a fulfilled order, a purchase order)."""
    document = _lock_sale(document)
    _require(document, "issue")
    invoice = None
    if document.kind == Kind.CREDIT_NOTE:
        invoice = _locked(document.source)
        _check_credit(document, invoice)
    if not document.number:
        document.number = next_number(document.kind)
    if inventory_on():
        if document.kind == Kind.INVOICE:
            lines = _still_to_take(document)
            _move(document, lines, into=False)
            document.stock_applied = bool(lines) or not _stock_lines(document)
        elif document.kind == Kind.CREDIT_NOTE and document.restock:
            _move(document, _stock_lines(document), into=True, back=True)
            document.stock_applied = True
        elif document.kind == Kind.BILL and document.source_id is None:
            _move(document, _stock_lines(document), into=True)
            document.stock_applied = True
    _keep_costs(document)
    if document.kind == Kind.INVOICE and not document.due_date:
        document.due_date = document.issue_date
    if invoice is not None:  # what's still owed goes first; the rest is refunded
        document.amount_credited = min(max(invoice.balance, ZERO), document.total)
    _set_status(document, Status.ISSUED)
    if invoice is not None:
        _update_credited(invoice)
    return document


def _check_credit(note, invoice) -> None:
    """A credit note can't take back more than its invoice has left."""
    if invoice.status != Status.ISSUED:
        raise OrderError(f"{invoice} isn't issued, so it can't be credited.")
    credited = _copied(invoice, Kind.CREDIT_NOTE, status=Status.ISSUED)
    invoiced = {line.pk: line for line in invoice.lines.all()}
    wanted = {}
    for line in note.lines.all():
        if line.from_line in invoiced:
            wanted[line.from_line] = wanted.get(line.from_line, ZERO) + line.quantity
    for pk, quantity in wanted.items():
        left = invoiced[pk].quantity - credited.get(pk, ZERO)
        if quantity > left:
            raise OrderError(
                f"{invoiced[pk].description}: only {max(left, ZERO).normalize():f} left to "
                f"credit on {invoice}."
            )
    notes = _live(invoice, Kind.CREDIT_NOTE, Status.ISSUED)
    left = invoice.total - sum((n.total for n in notes), ZERO)
    # Tax is rounded on each document, so several credit notes can be a few cents over.
    if note.total > left + Decimal("0.05"):
        raise OrderError(f"That's more than the {left} left to credit on {invoice}.")


def _update_credited(invoice) -> None:
    notes = Document.objects.filter(
        source=invoice, kind=Kind.CREDIT_NOTE, status=Status.ISSUED
    ).aggregate(total=Sum("amount_credited"))
    invoice.amount_credited = money(notes["total"] or ZERO)
    invoice.save()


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
    """Void an issued invoice, credit note or bill with no payments. Stock it moved
    goes back."""
    document = _lock_sale(document)
    invoice = _locked(document.source) if document.kind == Kind.CREDIT_NOTE else None
    _require(document, "void")
    if document.stock_applied and inventory_on():
        reference = f"{document.number} void"
        if document.kind == Kind.INVOICE:
            _move(document, _to_put_back(document), into=True, back=True, reference=reference)
        else:
            _move(document, _stock_lines(document), into=False, back=True, reference=reference)
        document.stock_applied = False
    _set_status(document, Status.VOID)
    if invoice is not None:
        _update_credited(invoice)
    return document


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
        left = "to refund" if document.is_credit else "owed"
        raise OrderError(f"That's more than the {document.balance} still {left}.")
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
        kinds = ISSUED_KINDS if kind == Kind.CREDIT_NOTE else PAYABLE_KINDS
        found = found.filter(kind__in=kinds, status=Status.ISSUED).exclude(
            total__lte=F("amount_paid") + F("amount_credited")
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
        numbers[f"{kind}_owed"] = Sum(
            F("total") - F("amount_paid") - F("amount_credited"), filter=this
        )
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
    issued = Document.objects.filter(
        kind__in=(Kind.INVOICE, Kind.CREDIT_NOTE), status=Status.ISSUED
    )
    starts = _month_starts(months, today)
    year_start = today.replace(month=1, day=1)
    sums = {"year": Sum(SIGNED_TOTAL, filter=Q(issue_date__gte=year_start))}
    for i, start in enumerate(starts):
        month = Q(issue_date__gte=start)
        if i + 1 < len(starts):
            month &= Q(issue_date__lt=starts[i + 1])
        sums[f"m{i}"] = Sum(SIGNED_TOTAL, filter=month)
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
        .annotate(net=Sum(SIGNED_TOTAL))
        .order_by("-net")[:5]
    )
    received = Payment.objects.filter(date__gte=today.replace(day=1)).aggregate(
        invoices=Sum("amount", filter=Q(document__kind=Kind.INVOICE)),
        refunds=Sum("amount", filter=Q(document__kind=Kind.CREDIT_NOTE)),
    )
    unpaid = unpaid_summaries()
    return {
        **steps,
        "invoices_unpaid": unpaid[Kind.INVOICE]["count"],
        "owed": unpaid[Kind.INVOICE]["owed"],
        "overdue": unpaid[Kind.INVOICE]["overdue"],
        "paid_this_month": (received["invoices"] or ZERO) - (received["refunds"] or ZERO),
        "bills_unpaid": unpaid[Kind.BILL]["count"],
        "by_month": by_month,
        "month_max": max((m["total"] for m in by_month), default=ZERO),
        "top_customers": [
            {"contact_name": row["contact_name"], "total": row["net"]}
            for row in top
            if row["net"] > 0
        ],
        "year_total": totals["year"] or ZERO,
    }


def lifecycle(document) -> list[dict]:
    """The steps a document's family goes through, for the flow chart on its
    page: quote → sales order → invoice → paid (→ credit note), or purchase
    order → goods received → bill → paid. Each step: label, icon, state ("done",
    "current", "todo" or "skipped") and the document at that step, if any."""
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
    live = [d for d in family if d.status not in NOT_LIVE]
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
        paid_docs = [by_kind[Kind.INVOICE]] if Kind.INVOICE in by_kind else []
    else:
        steps = [("Purchase order", "truck", Kind.PURCHASE_ORDER)]
        steps.append(("Goods received", "package-plus", "received"))
        steps.append(("Bill", "banknote", Kind.BILL))
        paid_docs = [d for d in live if d.kind == Kind.BILL]  # one per delivery

    order = [kind for _, _, kind in steps]
    current_at = order.index(document.kind) if document.kind in order else len(order)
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
    states = {d.payment_state for d in paid_docs}
    paid = states == {"paid"}
    part = not paid and bool(states & {"paid", "partly paid"})
    if any(d.amount_credited for d in paid_docs) and not any(d.amount_paid for d in paid_docs):
        settled = "Part credited" if part else "Credited"  # no money came in
    else:
        settled = "Partly paid" if part else "Paid"
    result.append(
        {
            "label": settled,
            "icon": "circle-dollar-sign",
            "state": "done" if paid else ("current" if part else "todo"),
            "document": None,
        }
    )
    credit = by_kind.get(Kind.CREDIT_NOTE)
    if credit is not None:
        state = "current" if credit.pk == document.pk else "done"
        result.append(
            {"label": "Credit note", "icon": "rotate-ccw", "state": state, "document": credit}
        )
    return result


# --- reports ------------------------------------------------------------------


def _month_key(day):
    return day.replace(day=1)


def _issued_between(kinds, start, end) -> QuerySet:
    return Document.objects.filter(
        kind__in=kinds, status=Status.ISSUED, issue_date__gte=start, issue_date__lt=end
    )


def _costs(documents) -> tuple[dict, dict]:
    """({month: cost of goods sold}, {month: goods bought for stock}) for issued
    documents. Lines keep what a product cost when they were issued; ones from
    before that use its cost price now. Goods credited but not returned stay a cost."""
    sold, stocked = {}, {}
    rows = (
        DocumentLine.objects.filter(document__in=documents, product_id__isnull=False)
        .exclude(document__kind=Kind.CREDIT_NOTE, document__restock=False)
        .annotate(month=TruncMonth("document__issue_date"))
    )

    def add(kind, month, cost, amount):
        month = _month_key(month)
        if kind == Kind.BILL:
            stocked[month] = stocked.get(month, ZERO) + amount
        else:
            sign = -1 if kind == Kind.CREDIT_NOTE else 1
            sold[month] = sold.get(month, ZERO) + sign * money(cost)

    # Lines that kept their cost add up in the database; older ones come per product.
    found = list(
        rows.annotate(older=Case(When(unit_cost__isnull=True, then=F("product_id"))))
        .values("document__kind", "month", "older")
        .annotate(
            cost=Sum(F("quantity") * F("unit_cost")), wanted=Sum("quantity"), bought=Sum("amount")
        )
        .order_by()
    )
    older = {row["older"] for row in found if row["older"]}
    prices = _stock().unit_costs(older) if older and inventory_on() else {}
    for row in found:
        cost = row["cost"]
        if row["older"]:
            price = prices.get(row["older"])
            if price is None:  # not kept in stock
                continue
            cost = row["wanted"] * price
        add(row["document__kind"], row["month"], cost, row["bought"])
    return sold, stocked


def month_totals(start, end) -> dict:
    """{"invoice": {first of the month: total before tax}, "goods": {…}, "bill": {…}}
    for what's dated from `start` up to, not including, `end`: sales less credit
    notes, what the goods sold cost, and bills for anything not kept in stock."""
    documents = _issued_between(ISSUED_KINDS, start, end)
    rows = (
        documents.annotate(month=TruncMonth("issue_date"))
        .values("kind", "month")
        .annotate(net=Sum(SIGNED_SUBTOTAL))
        .order_by()
    )
    sales, bills = {}, {}
    for row in rows:
        into = bills if row["kind"] == Kind.BILL else sales
        month = _month_key(row["month"])
        into[month] = into.get(month, ZERO) + (row["net"] or ZERO)
    goods, stocked = _costs(documents)
    for month, amount in stocked.items():
        bills[month] = bills.get(month, ZERO) - amount
    return {Kind.INVOICE.value: sales, "goods": goods, Kind.BILL.value: bills}


def report(kind, start, end) -> dict:
    """Issued invoices less credit notes (kind=invoice) or recorded bills
    (kind=bill) dated from `start` up to, not including, `end`: totals, per
    month, per contact and per product, and the payments in the same period."""
    kinds = (Kind.INVOICE, Kind.CREDIT_NOTE) if kind == Kind.INVOICE else (kind,)
    found = _issued_between(kinds, start, end)
    # Totals, the count and the months from one pass over the documents.
    totals = {"subtotal": ZERO, "tax": ZERO, "total": ZERO, "outstanding": ZERO}
    months, count, credited = {}, 0, ZERO
    rows = found.values_list(
        "kind", "issue_date", "subtotal", "tax_total", "total", "amount_paid", "amount_credited"
    )
    for doc_kind, issue_date, subtotal, tax, total, paid, credit in rows:
        sign = 1
        if doc_kind == Kind.CREDIT_NOTE:
            sign, credited = -1, credited + total
        else:
            count += 1
            totals["outstanding"] += total - paid - credit
        totals["subtotal"] += sign * subtotal
        totals["tax"] += sign * tax
        totals["total"] += sign * total
        key = _month_key(issue_date)
        months[key] = months.get(key, ZERO) + sign * total
    by_contact = [
        {"contact_name": row["contact_name"], "total": row["net"], "count": row["count"]}
        for row in found.values("contact_name")
        .annotate(net=Sum(SIGNED_TOTAL), count=Count("id", filter=Q(kind=kind)))
        .order_by("-net")[:10]
    ]

    def signed(name):
        return Case(When(document__kind=Kind.CREDIT_NOTE, then=-F(name)), default=F(name))

    by_product = [
        {
            "sku": row["sku"],
            "description": row["description"],
            "quantity": row["net_quantity"],
            "amount": row["net_amount"],
        }
        for row in DocumentLine.objects.filter(document__in=found)
        .values("sku", "description")
        .annotate(net_quantity=Sum(signed("quantity")), net_amount=Sum(signed("amount")))
        .order_by("-net_amount")[:10]
    ]
    payments = Payment.objects.filter(date__gte=start, date__lt=end).aggregate(
        taken=Sum("amount", filter=Q(document__kind=kind)),
        refunds=Sum("amount", filter=Q(document__kind=Kind.CREDIT_NOTE)),
    )
    refunds = (payments["refunds"] or ZERO) if kind == Kind.INVOICE else ZERO
    return {
        "count": count,
        **totals,
        "credited": credited,
        "months": [{"month": k, "total": v} for k, v in sorted(months.items())],
        "by_contact": by_contact,
        "by_product": by_product,
        "payments": (payments["taken"] or ZERO) - refunds,
    }
