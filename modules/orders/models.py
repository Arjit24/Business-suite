"""Quotes, sales orders, invoices, credit notes, purchase orders and bills, with
their lines, taxes and payments. Other modules use `modules.orders.services`.

All kinds are one `Document` model: they share their shape, and the flow
between them (quote → order → invoice → credit note, purchase order → bill)
is a conversion that copies the lines into a new document of the next kind.
"""

from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models.functions import Lower
from django.urls import reverse
from django.utils import timezone

from core.models import Audited, BaseModel

ZERO = Decimal("0")
CENT = Decimal("0.01")


def money(value) -> Decimal:
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def money_field(verbose_name=None, **kwargs):
    return models.DecimalField(
        verbose_name, max_digits=14, decimal_places=2, default=ZERO, **kwargs
    )


def rate_label(name, rate) -> str:
    """ "VAT (20%)"; a name that says the rate already, like "GST 18%", as it is."""
    percent = f"{Decimal(rate).normalize():f}%"
    return name if percent in name.split() else f"{name} ({percent})"


class TaxRate(Audited, BaseModel):
    """A named tax with a percentage ("VAT 20%", "Sales tax 8.25%").

    Rates are copied onto each document when they're applied, so changing or
    removing a rate never changes documents already made.
    """

    name = models.CharField(max_length=50, help_text="As it should appear on documents.")
    rate = models.DecimalField(
        "rate (%)",
        max_digits=6,
        decimal_places=3,
        validators=[MinValueValidator(ZERO), MaxValueValidator(Decimal("100"))],
    )
    is_active = models.BooleanField("active", default=True)
    is_default = models.BooleanField(
        "add to new documents", default=False, help_text="Ticked on new documents."
    )
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "name"]
        constraints = [
            models.UniqueConstraint(
                Lower("name"),
                name="orders_taxrate_name_unique",
                violation_error_message="Another tax rate already has this name.",
            ),
        ]

    def __str__(self):
        return rate_label(self.name, self.rate)


class ProductTax(Audited, BaseModel):
    """The tax a product usually has, set on its page (modules.orders.product_tax).
    No row: the document's taxes. A row without a rate: no tax."""

    product_id = models.UUIDField(unique=True)
    tax_rate = models.ForeignKey(
        TaxRate, on_delete=models.CASCADE, null=True, blank=True, related_name="+"
    )

    class Meta:
        verbose_name = "product's usual tax"
        verbose_name_plural = "products' usual taxes"

    def __str__(self):
        return str(self.tax_rate) if self.tax_rate_id else "No tax"


class Kind(models.TextChoices):
    QUOTE = "quote", "Quote"
    ORDER = "order", "Sales order"
    INVOICE = "invoice", "Invoice"
    CREDIT_NOTE = "credit_note", "Credit note"
    PURCHASE_ORDER = "purchase_order", "Purchase order"
    BILL = "bill", "Bill"


SALES_KINDS = (Kind.QUOTE, Kind.ORDER, Kind.INVOICE, Kind.CREDIT_NOTE)
PURCHASE_KINDS = (Kind.PURCHASE_ORDER, Kind.BILL)
PAYABLE_KINDS = (Kind.INVOICE, Kind.BILL)  # someone owes money on these
# Issued once, then fixed; money moves on them (on a credit note: refunds).
ISSUED_KINDS = (Kind.INVOICE, Kind.CREDIT_NOTE, Kind.BILL)
# Numbered when issued, not when made, so a deleted draft leaves no gap.
NUMBERED_ON_ISSUE = (Kind.INVOICE, Kind.CREDIT_NOTE)
DEFAULT_PREFIXES = {
    Kind.QUOTE: "Q-",
    Kind.ORDER: "SO-",
    Kind.INVOICE: "INV-",
    Kind.CREDIT_NOTE: "CN-",
    Kind.PURCHASE_ORDER: "PO-",
    Kind.BILL: "BILL-",
}
URL_KINDS = {
    Kind.QUOTE: "quotes",
    Kind.ORDER: "sales-orders",
    Kind.INVOICE: "invoices",
    Kind.CREDIT_NOTE: "credit-notes",
    Kind.PURCHASE_ORDER: "purchase-orders",
    Kind.BILL: "bills",
}


class NumberSequence(Audited, BaseModel):
    """How documents of one kind are numbered: prefix + zero-padded number."""

    kind = models.CharField(max_length=20, choices=Kind.choices, unique=True)
    prefix = models.CharField(max_length=20, blank=True)
    next_number = models.PositiveIntegerField(default=1, validators=[MinValueValidator(1)])
    padding = models.PositiveSmallIntegerField(
        "digits", default=4, validators=[MaxValueValidator(10)], help_text="4 gives 0001."
    )

    class Meta:
        ordering = ["kind"]

    def __str__(self):
        return f"{self.get_kind_display()}: {self.format(self.next_number)}"

    def format(self, number: int) -> str:
        return f"{self.prefix}{number:0{self.padding}d}"


class Status(models.TextChoices):
    DRAFT = "draft", "Draft"
    SENT = "sent", "Sent"
    ACCEPTED = "accepted", "Accepted"
    DECLINED = "declined", "Declined"
    OPEN = "open", "Open"
    FULFILLED = "fulfilled", "Fulfilled"
    ISSUED = "issued", "Issued"
    ORDERED = "ordered", "Ordered"
    PARTIAL = "partial", "Partly received"
    RECEIVED = "received", "Received"
    CANCELLED = "cancelled", "Cancelled"
    VOID = "void", "Void"


FIRST_STATUS = {
    Kind.QUOTE: Status.DRAFT,
    Kind.ORDER: Status.OPEN,
    Kind.INVOICE: Status.DRAFT,
    Kind.CREDIT_NOTE: Status.DRAFT,
    Kind.PURCHASE_ORDER: Status.DRAFT,
    Kind.BILL: Status.DRAFT,
}


class Document(Audited, BaseModel):
    kind = models.CharField(max_length=20, choices=Kind.choices, db_index=True)
    # Empty while an invoice or credit note is a draft (NUMBERED_ON_ISSUE).
    number = models.CharField(max_length=40, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices)
    # Contacts are shared; documents keep a copy of the name and address as
    # they were, so editing the contact later doesn't rewrite old documents.
    contact = models.ForeignKey("contacts.Contact", on_delete=models.PROTECT, related_name="+")
    contact_name = models.CharField(max_length=200)
    contact_address = models.TextField(blank=True)
    issue_date = models.DateField("date", default=timezone.localdate)
    due_date = models.DateField(null=True, blank=True)
    reference = models.CharField(
        max_length=100,
        blank=True,
        help_text="Their order number, or the supplier's invoice number.",
    )
    notes = models.TextField(blank=True, help_text="Shown on the document.")
    terms = models.TextField("terms", blank=True, help_text="Payment or delivery terms.")
    currency = models.CharField(max_length=3, blank=True)
    source = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="derived"
    )
    subtotal = money_field()
    tax_total = money_field()
    total = money_field()
    amount_paid = money_field()
    # On an invoice: how much its credit notes took off what's owed. On a credit
    # note: the part that went on the invoice; the rest is refunded.
    amount_credited = money_field()
    stock_applied = models.BooleanField(
        default=False, help_text="Stock has been taken out (sales) or put in (purchases)."
    )
    restock = models.BooleanField(
        "the goods came back",
        default=True,
        help_text="Credit notes only: put the goods back in stock when it's issued.",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    emailed_at = models.DateTimeField("last emailed", null=True, blank=True)
    reminded_at = models.DateTimeField("last reminder", null=True, blank=True)

    audit_exclude = frozenset({"subtotal", "tax_total", "total"})

    class Meta:
        ordering = ["-issue_date", "-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["kind", "number"],
                condition=~models.Q(number=""),
                name="orders_document_number_unique",
            ),
        ]

    def __str__(self):
        if not self.number:
            return f"Draft {self.get_kind_display().lower()}"
        return f"{self.get_kind_display()} {self.number}"

    @property
    def number_label(self) -> str:
        return self.number or "Draft"

    @property
    def file_name(self) -> str:
        return f"{self.number or 'draft-' + self.kind.replace('_', '-')}.pdf"

    def get_absolute_url(self):
        return reverse("orders:detail", args=[self.pk])

    @property
    def is_sale(self) -> bool:
        return self.kind in SALES_KINDS

    @property
    def is_payable(self) -> bool:
        return self.kind in ISSUED_KINDS

    @property
    def is_credit(self) -> bool:
        return self.kind == Kind.CREDIT_NOTE

    @property
    def balance(self) -> Decimal:
        """Still owed; on a credit note, still to refund."""
        return self.total - self.amount_paid - self.amount_credited

    @property
    def payment_state(self) -> str:
        if not self.is_payable or self.status != Status.ISSUED:
            return ""
        if self.balance <= 0:
            return "paid"
        return "partly paid" if self.amount_paid > 0 or self.amount_credited > 0 else "unpaid"

    @property
    def is_overdue(self) -> bool:
        return bool(
            self.payment_state in ("unpaid", "partly paid")
            and self.due_date
            and self.due_date < timezone.localdate()
        )

    @property
    def status_label(self) -> str:
        if self.kind == Kind.BILL and self.status == Status.ISSUED:
            return "Recorded"
        if self.payment_state == "paid":
            if self.is_credit:
                return "Refunded" if self.amount_paid else "Credited"
            return "Paid" if self.amount_paid or not self.amount_credited else "Credited"
        return self.get_status_display()

    @property
    def date_label(self) -> str:
        return "Valid until" if self.kind == Kind.QUOTE else "Due"


class DocumentLine(Audited, BaseModel):
    document = models.ForeignKey(Document, on_delete=models.CASCADE, related_name="lines")
    position = models.PositiveIntegerField(default=0)
    # The product, if the line is for one. Kept as an id plus a copy of the
    # SKU: Orders works without Inventory and never reads its tables.
    product_id = models.UUIDField(null=True, blank=True)
    sku = models.CharField("SKU", max_length=64, blank=True)
    description = models.CharField(max_length=255)
    quantity = models.DecimalField(
        max_digits=14,
        decimal_places=3,
        default=Decimal("1"),
        validators=[MinValueValidator(Decimal("0.001"))],
    )
    unit = models.CharField(max_length=20, blank=True)
    unit_price = money_field(validators=[MinValueValidator(ZERO)])
    discount_percent = models.DecimalField(
        "discount (%)",
        max_digits=5,
        decimal_places=2,
        default=ZERO,
        validators=[MinValueValidator(ZERO), MaxValueValidator(Decimal("100"))],
    )
    amount = money_field()
    # The taxes on this line as they were when chosen: [{"name", "rate", "tax_rate"}].
    # DocumentTax holds what they come to for the document.
    taxes = models.JSONField(default=list, blank=True)
    # The line this one was copied from (an id, not a link: a purchase order's lines
    # are replaced when it's edited). Billed and credited amounts are added up by it.
    from_line = models.UUIDField(null=True, blank=True, db_index=True, editable=False)
    # Set on issuing, for a product kept in stock: what one cost (cost of goods sold).
    unit_cost = models.DecimalField(
        max_digits=14, decimal_places=2, null=True, blank=True, editable=False
    )
    quantity_received = models.DecimalField(
        max_digits=14, decimal_places=3, default=ZERO, help_text="Purchase orders only."
    )

    class Meta:
        ordering = ["position", "created_at"]

    def __str__(self):
        return f"{self.document.number_label}: {self.description}"

    def compute_amount(self) -> Decimal:
        gross = self.quantity * self.unit_price
        return money(gross * (Decimal("100") - self.discount_percent) / Decimal("100"))

    @property
    def quantity_outstanding(self) -> Decimal:
        return max(self.quantity - self.quantity_received, ZERO)

    @property
    def tax_label(self) -> str:
        """The line's taxes for a table: "18%", "20% + 1%" or "" for none."""
        return " + ".join(f"{Decimal(tax['rate']).normalize():f}%" for tax in self.taxes)


class DocumentTax(Audited, BaseModel):
    """What one tax comes to on a document, worked out from its lines' taxes
    (and split by a plugin, e.g. GST into CGST and SGST)."""

    document = models.ForeignKey(Document, on_delete=models.CASCADE, related_name="taxes")
    tax_rate = models.ForeignKey(
        TaxRate, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    name = models.CharField(max_length=50)
    rate = models.DecimalField(max_digits=6, decimal_places=3)
    base = money_field(help_text="The amount the tax is worked out on.")
    amount = money_field()
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["position"]

    def __str__(self):
        return f"{self.name} {self.rate.normalize():f}%"


class Payment(Audited, BaseModel):
    """Money received for an invoice, paid for a bill, or refunded for a credit note."""

    class Method(models.TextChoices):
        CASH = "cash", "Cash"
        BANK = "bank", "Bank transfer"
        CARD = "card", "Card"
        CHEQUE = "cheque", "Cheque"
        ONLINE = "online", "Online payment"
        OTHER = "other", "Other"

    document = models.ForeignKey(Document, on_delete=models.PROTECT, related_name="payments")
    date = models.DateField(default=timezone.localdate)
    amount = money_field(validators=[MinValueValidator(CENT)])
    method = models.CharField(max_length=20, choices=Method.choices, default=Method.BANK)
    reference = models.CharField(max_length=100, blank=True)
    note = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["date", "created_at"]

    def __str__(self):
        return f"{self.amount} for {self.document.number_label}"


class RecurringInvoice(Audited, BaseModel):
    """Repeat an invoice on a schedule: rent, retainers, subscriptions.

    The n-th copy is dated `starts_on` plus n periods, so a monthly invoice
    started on the 31st lands on the last day of shorter months and comes
    back to the 31st after them. The daily job (orders.recurring.run) makes
    the copies that are due.
    """

    class Every(models.TextChoices):
        WEEK = "week", "Week"
        MONTH = "month", "Month"
        QUARTER = "quarter", "Quarter"
        YEAR = "year", "Year"

    class Then(models.TextChoices):
        DRAFT = "draft", "Keep it as a draft to check"
        ISSUE = "issue", "Issue it"
        EMAIL = "email", "Issue it and email it to the customer"

    template = models.ForeignKey(
        Document, on_delete=models.PROTECT, related_name="recurring", verbose_name="invoice to copy"
    )
    every = models.CharField(
        "repeat every", max_length=10, choices=Every.choices, default=Every.MONTH
    )
    interval = models.PositiveSmallIntegerField(
        "how many", default=1, help_text="2 with Month means every two months."
    )
    starts_on = models.DateField("first copy on")
    ends_on = models.DateField("last copy on or before", null=True, blank=True)
    then = models.CharField(
        "each new invoice", max_length=10, choices=Then.choices, default=Then.DRAFT
    )
    is_active = models.BooleanField("running", default=True)
    made = models.PositiveIntegerField("copies made", default=0)
    next_on = models.DateField("next copy on")
    last_document = models.ForeignKey(
        Document, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    last_error = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["next_on"]

    def __str__(self):
        return f"{self.template.contact_name}: every {self.describe_every()}"

    def describe_every(self) -> str:
        unit = self.get_every_display().lower()
        return unit if self.interval == 1 else f"{self.interval} {unit}s"
