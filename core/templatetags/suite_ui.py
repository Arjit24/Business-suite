"""Small template helpers for the look of the suite.

{% load suite_ui %}
{% icon "package" %}            an icon from static/vendor/lucide/sprite.svg
{% icon "plus" "icon-sm" %}     with an extra class
{% badge document.status %}     a coloured status pill
"""

from django import template
from django.templatetags.static import static
from django.utils.html import format_html

register = template.Library()


@register.simple_tag
def icon(name, extra=""):
    classes = f"icon {extra}".strip()
    return format_html(
        '<svg class="{}" aria-hidden="true" focusable="false"><use href="{}#{}"></use></svg>',
        classes,
        static("vendor/lucide/sprite.svg"),
        name,
    )


# Status words used across modules, and the colour each one gets.
TONES = {
    "green": {
        "paid",
        "accepted",
        "won",
        "fulfilled",
        "received",
        "issued",
        "active",
        "done",
        "complete",
        "completed",
        "in stock",
        "on",
        "customer",
        "default",
    },
    "amber": {
        "sent",
        "partly paid",
        "partly received",
        "part paid",
        "pending",
        "due",
        "low",
        "open",
        "lead",
        "low stock",
        "planned",
    },
    "red": {"overdue", "void", "declined", "lost", "cancelled", "out of stock", "unpaid", "off"},
    "blue": {"draft", "new", "vendor", "confirmed", "ordered", "issued", "partly received"},
}


def tone_for(text) -> str:
    word = str(text).strip().lower()
    for tone, words in TONES.items():
        if word in words:
            return tone
    return "grey"


@register.simple_tag
def badge(text, tone=""):
    return format_html('<span class="badge badge-{}">{}</span>', tone or tone_for(text), text)


@register.filter
def percent_of(value, total):
    """Width for a bar: value as a percentage of total, 0–100."""
    try:
        value, total = float(value), float(total)
    except (TypeError, ValueError):
        return 0
    if total <= 0:
        return 0
    return max(0, min(100, round(value * 100 / total, 1)))


SYMBOLS = {
    "USD": "$",
    "EUR": "€",
    "GBP": "£",
    "INR": "₹",
    "JPY": "¥",
    "CNY": "¥",
    "AUD": "A$",
    "CAD": "C$",
    "CHF": "CHF ",
    "NZD": "NZ$",
    "SGD": "S$",
    "HKD": "HK$",
    "ZAR": "R ",
    "AED": "AED ",
    "BRL": "R$",
    "MXN": "MX$",
    "KRW": "₩",
    "NGN": "₦",
    "KES": "KSh ",
}


@register.simple_tag(takes_context=True)
def money(context, value, currency="", compact=False):
    """1234.5 → "€1,234.50" in the business currency (or the one given).
    compact=True rounds to whole units ("€1,235") for summaries and charts."""
    from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

    code = currency or context.get("business_currency") or ""
    step = Decimal("1") if compact else Decimal("0.01")
    try:
        amount = Decimal(value or 0).quantize(step, rounding=ROUND_HALF_UP)
    except (InvalidOperation, TypeError, ValueError):
        return value
    sign = "−" if amount < 0 else ""
    text = f"{abs(amount):,.0f}" if compact else f"{abs(amount):,.2f}"
    symbol = SYMBOLS.get(str(code).upper(), f"{code} " if code else "")
    return f"{sign}{symbol}{text}"


@register.filter
def full_stop(value):
    """End a sentence once: "Asha Tea" → "Asha Tea.", "Asha Tea Co." stays as it is."""
    text = str(value or "").rstrip()
    return text if text.endswith((".", "!", "?")) else f"{text}."


@register.filter
def qty(value):
    """1.500 → 1.5, 2.000 → 2, 1200 → 1,200."""
    try:
        text = f"{value.normalize():,f}"
    except AttributeError:
        return value
    return text


@register.filter
def initials(name):
    """ "Acme Traders" → "AT", "asha" → "AS"."""
    parts = str(name or "").split()
    if len(parts) > 1:
        return (parts[0][0] + parts[1][0]).upper()
    return str(name or "?")[:2].upper()


@register.simple_tag
def extra_rows(page_key, instance):
    """Facts plugins add to a page: [(label, value)] (hook "page.extra_rows")."""
    from core.hooks import collect

    return collect("page.extra_rows", page_key, instance)
