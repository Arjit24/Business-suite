"""Amounts as people read them: digit groups and the currency's sign."""

from decimal import ROUND_HALF_UP, Decimal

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
# Grouped in lakhs and crores: 12,34,567 rather than 1,234,567.
LAKHS = frozenset({"INR", "BDT", "NPR", "PKR"})


def group(value, currency="", places=2) -> str:
    """1234567.5 → "1,234,567.50", or "12,34,567.50" for a currency counted in lakhs."""
    step = Decimal(1).scaleb(-places)
    rounded = Decimal(value).quantize(step, rounding=ROUND_HALF_UP)
    text = f"{rounded if rounded else abs(rounded):,f}"  # never "-0"
    if str(currency).upper() not in LAKHS:
        return text
    whole, dot, rest = text.replace(",", "").partition(".")
    sign, digits = ("-", whole[1:]) if whole.startswith("-") else ("", whole)
    head, tail = digits[:-3], digits[-3:]
    parts = []
    while head:
        parts.insert(0, head[-2:])
        head = head[:-2]
    return f"{sign}{','.join([*parts, tail])}{dot}{rest}"


def amount(value, currency="", places=2) -> str:
    """-1234.5 → "−€1,234.50"."""
    text = group(value, currency, places)
    code = str(currency or "").upper()
    symbol = SYMBOLS.get(code, f"{currency} " if currency else "")
    return f"−{symbol}{text[1:]}" if text.startswith("-") else f"{symbol}{text}"
