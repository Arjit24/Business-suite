"""Orders' steps in the getting-started guide (the "guide.steps" hook)."""

from core.hooks import GuideStep


def steps():
    from modules.orders.models import SALES_KINDS, Document

    return [
        GuideStep(
            key="orders.first_sale",
            title="Make your first quote or invoice",
            text="Pick a customer, add what you're selling, and print or email it.",
            url_name="orders:create",
            url_args=("invoices",),
            action="New invoice",
            also=("or a quote", "orders:create", ("quotes",)),
            done=lambda: Document.objects.filter(kind__in=SALES_KINDS).exists(),
            order=60,
            icon="receipt",
            permission="orders.manage_orders",
        )
    ]
