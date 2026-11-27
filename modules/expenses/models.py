"""What the business spends money on, by category, with the receipt.

A billable expense can be put on an Orders invoice for the customer; it then
keeps the invoice's id (not a foreign key) and is locked.
"""

import uuid
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.validators import FileExtensionValidator, MinValueValidator
from django.db import models
from django.db.models.functions import Lower
from django.urls import reverse
from django.utils import timezone

from core.models import Audited, BaseModel

ZERO = Decimal("0")
RECEIPT_TYPES = ["pdf", "jpg", "jpeg", "png", "webp", "heic"]


def receipt_path(_instance, filename):
    """expenses/2026/11/<random>.pdf: the name can't be guessed."""
    suffix = Path(filename).suffix.lower()[:6]
    return f"expenses/{timezone.localdate():%Y/%m}/{uuid.uuid4().hex}{suffix}"


class Category(Audited, BaseModel):
    name = models.CharField(max_length=60)
    position = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField("active", default=True)

    class Meta:
        ordering = ["position", "name"]
        verbose_name_plural = "categories"
        constraints = [
            models.UniqueConstraint(
                Lower("name"),
                name="expenses_category_name_unique",
                violation_error_message="There's already a category with this name.",
            )
        ]

    def __str__(self):
        return self.name


class Expense(Audited, BaseModel):
    class Method(models.TextChoices):
        CASH = "cash", "Cash"
        BANK = "bank", "Bank transfer"
        CARD = "card", "Card"
        UPI = "upi", "Mobile payment"
        OTHER = "other", "Other"

    date = models.DateField(default=timezone.localdate)
    category = models.ForeignKey(Category, on_delete=models.PROTECT, related_name="expenses")
    description = models.CharField(max_length=200)
    amount = models.DecimalField(
        "amount paid",
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
        help_text="The total you paid, tax included.",
    )
    tax_amount = models.DecimalField(
        "tax included",
        max_digits=14,
        decimal_places=2,
        default=ZERO,
        validators=[MinValueValidator(ZERO)],
        help_text="The tax in that amount, if the receipt shows it.",
    )
    method = models.CharField("paid by", max_length=10, choices=Method.choices, default=Method.BANK)
    vendor = models.ForeignKey(
        "contacts.Contact",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="paid to",
    )
    reference = models.CharField(max_length=60, blank=True)
    receipt = models.FileField(
        upload_to=receipt_path,
        blank=True,
        validators=[FileExtensionValidator(RECEIPT_TYPES)],
        help_text="A photo or PDF of the receipt, up to 10 MB.",
    )
    note = models.TextField(blank=True)
    billable = models.BooleanField(
        "charge to a customer", default=False, help_text="Put it on the customer's next invoice."
    )
    customer = models.ForeignKey(
        "contacts.Contact", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    invoice_id = models.UUIDField(null=True, blank=True)
    invoice_label = models.CharField(max_length=60, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )

    class Meta:
        ordering = ["-date", "-created_at"]

    def __str__(self):
        return f"{self.description} ({self.date:%Y-%m-%d})"

    def get_absolute_url(self):
        return reverse("expenses:expense", args=[self.pk])

    @property
    def is_invoiced(self) -> bool:
        return self.invoice_id is not None

    @property
    def net_amount(self) -> Decimal:
        return self.amount - self.tax_amount
