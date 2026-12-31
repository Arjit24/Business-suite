"""A product's usual tax, on Inventory's product page.

Orders keeps it (`ProductTax`, by product id) and adds the field and the fact
through the core's hooks, so Inventory knows nothing about taxes."""

from django import forms

from core.hooks import ExtraField
from modules.orders.models import ProductTax, TaxRate

DOCUMENT, NO_TAX = "", "none"


def _row(product) -> ProductTax | None:
    return ProductTax.objects.filter(product_id=product.pk).select_related("tax_rate").first()


def _save(product, value) -> None:
    row = ProductTax.objects.filter(product_id=product.pk).first()
    if value == DOCUMENT:
        if row is not None:
            row.delete()
        return
    row = row or ProductTax(product_id=product.pk)
    row.tax_rate_id = None if value == NO_TAX else value
    row.save()


def extra_fields(form_key, instance):
    """Hook "form.extra_fields"."""
    if form_key != "inventory.product":
        return []
    row = _row(instance) if instance else None
    rates = list(TaxRate.objects.filter(is_active=True))
    if row is not None and row.tax_rate_id and row.tax_rate not in rates:
        rates.append(row.tax_rate)
    if not rates:
        return []
    initial = DOCUMENT if row is None else str(row.tax_rate_id or NO_TAX)
    return [
        ExtraField(
            "orders_tax",
            forms.ChoiceField(
                label="Usual tax",
                required=False,
                choices=[
                    (DOCUMENT, "The document's tax"),
                    (NO_TAX, "No tax"),
                    *((str(rate.pk), str(rate)) for rate in rates),
                ],
                help_text="Used on quotes, invoices and bills. You can change it on each line.",
            ),
            initial,
            _save,
            after="cost_price",
        )
    ]


def extra_rows(page_key, instance):
    """Hook "page.extra_rows"."""
    if page_key != "inventory.product":
        return []
    row = _row(instance)
    return [("Usual tax", str(row))] if row is not None else []
