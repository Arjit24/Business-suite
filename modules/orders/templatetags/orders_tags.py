from django import template

from core.request_cache import cached
from modules.orders import services
from modules.orders.models import rate_label

register = template.Library()


@register.simple_tag
def unpaid_invoices():
    return services.unpaid_summary()


@register.filter
def qty(value):
    """1.500 → 1.5, 2.000 → 2."""
    try:
        return f"{value.normalize():f}"
    except AttributeError:
        return value


@register.filter
def tax_label(tax):
    """ "VAT (20%)", or "GST 18%" when the name says it already."""
    return rate_label(tax.name, tax.rate)


@register.simple_tag
def orders_dashboard():
    # The dashboard's stats and its widget both use these: work them out once.
    return cached("orders_dashboard", services.dashboard)


@register.simple_tag
def doc_status(document):
    """A coloured status pill: Overdue, Unpaid, Partly paid, Paid, Draft, …"""
    from core.templatetags.suite_ui import badge

    if document.is_overdue:
        return badge("Overdue", "red")
    state = document.payment_state
    if document.is_credit and state in ("unpaid", "partly paid"):
        return badge("To refund", "amber")
    if state == "unpaid":
        return badge("Unpaid", "amber")
    if state == "partly paid":
        return badge("Partly paid" if document.amount_paid else "Part credited", "amber")
    label = document.status_label
    return badge(label, "green" if label == "Recorded" else "")
