"""Products, where stock is kept, how much is there, and every change to it.

Other modules use `modules.inventory.services`, never these models.
"""

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models.functions import Lower
from django.urls import reverse

from core.models import AppendOnlyError, Audited, BaseModel

ZERO = Decimal("0")
not_negative = MinValueValidator(ZERO)


def quantity_field(verbose_name=None, **kwargs):
    """Quantities allow fractions (kg, metres) up to 3 decimal places."""
    return models.DecimalField(
        verbose_name, max_digits=14, decimal_places=3, default=ZERO, **kwargs
    )


def money_field(verbose_name=None, **kwargs):
    return models.DecimalField(
        verbose_name, max_digits=12, decimal_places=2, default=ZERO, **kwargs
    )


class StockLocation(Audited, BaseModel):
    """A place stock is kept: a shop, a store room, a shelf, a van."""

    name = models.CharField(max_length=100)
    is_default = models.BooleanField(
        "default location",
        default=False,
        help_text="Where stock goes when nothing else is chosen (sales, purchase receipts).",
    )
    is_active = models.BooleanField("active", default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "name"]
        constraints = [
            models.UniqueConstraint(
                Lower("name"),
                name="inventory_location_name_unique",
                violation_error_message="Another location already has this name.",
            ),
            models.UniqueConstraint(
                fields=["is_default"],
                condition=models.Q(is_default=True),
                name="inventory_one_default_location",
            ),
        ]

    def __str__(self):
        return self.name

    def clean(self):
        if self.is_default and not self.is_active:
            raise ValidationError({"is_active": "The default location can't be inactive."})


class Product(Audited, BaseModel):
    """Something you sell or buy. Services work too: switch off stock tracking."""

    sku = models.CharField(
        "SKU", max_length=64, help_text="Your code for it. Must be unique; case doesn't matter."
    )
    alt_code = models.CharField(
        "other code", max_length=64, blank=True, help_text="Barcode, supplier code or old code."
    )
    name = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    category = models.CharField(max_length=100, blank=True)
    unit = models.CharField(
        max_length=20, default="each", help_text="How it's counted: each, kg, box, hour…"
    )
    sale_price = money_field(validators=[not_negative])
    cost_price = money_field(validators=[not_negative])
    track_stock = models.BooleanField(
        default=True, help_text="Switch off for services and anything you don't count."
    )
    reorder_level = quantity_field(
        validators=[not_negative],
        help_text="Shown as low on stock at or below this. 0 turns the alert off.",
    )
    min_order_qty = quantity_field(
        "minimum order quantity",
        validators=[not_negative],
        help_text="The smallest amount you order from a supplier, if there is one.",
    )
    image = models.ImageField(upload_to="products/", blank=True)
    is_active = models.BooleanField(
        "active", default=True, help_text="Inactive products are hidden from new orders."
    )

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                Lower("sku"),
                name="inventory_product_sku_unique",
                violation_error_message="Another product already has this SKU.",
            ),
        ]

    def __str__(self):
        return f"{self.sku} · {self.name}"

    def get_absolute_url(self):
        return reverse("inventory:product", args=[self.pk])

    def clean(self):
        self.sku = self.sku.strip()


class StockLevel(Audited, BaseModel):
    """How much of one product is at one location. Changed only by movements."""

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="levels")
    location = models.ForeignKey(StockLocation, on_delete=models.PROTECT, related_name="levels")
    quantity = quantity_field()

    class Meta:
        ordering = ["location__sort_order", "location__name"]
        constraints = [
            models.UniqueConstraint(
                fields=["product", "location"], name="inventory_level_product_location_unique"
            ),
        ]

    def __str__(self):
        return f"{self.product.sku} @ {self.location}"


class StockMovementQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise AppendOnlyError("Stock movements can't be changed.")

    def delete(self):
        raise AppendOnlyError("Stock movements can't be deleted.")


class StockMovement(Audited, BaseModel):
    """One change to stock. Append-only: a mistake is fixed by another movement."""

    class Kind(models.TextChoices):
        RECEIPT = "receipt", "Received"
        ISSUE = "issue", "Sent out"
        ADJUSTMENT = "adjustment", "Adjusted"
        TRANSFER = "transfer", "Moved"
        RETURN = "return", "Returned"

    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="movements")
    location = models.ForeignKey(StockLocation, on_delete=models.PROTECT, related_name="movements")
    kind = models.CharField(max_length=20, choices=Kind.choices)
    quantity = models.DecimalField(
        max_digits=14, decimal_places=3, help_text="Positive adds stock, negative removes it."
    )
    balance_after = models.DecimalField(max_digits=14, decimal_places=3)
    reference = models.CharField(max_length=100, blank=True)  # e.g. "INV-0003"
    note = models.CharField(max_length=255, blank=True)
    # What caused it, if another module did: e.g. ("orders.document", "<uuid>").
    source_type = models.CharField(max_length=100, blank=True)
    source_id = models.CharField(max_length=64, blank=True, db_index=True)

    objects = StockMovementQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.get_kind_display()} {self.quantity:+} {self.product.sku} @ {self.location}"

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise AppendOnlyError("Stock movements can't be changed.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AppendOnlyError("Stock movements can't be deleted.")
