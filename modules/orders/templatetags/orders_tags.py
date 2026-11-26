from django import template

from modules.orders import services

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
