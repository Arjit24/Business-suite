"""Tax per line.

Each `DocumentLine` keeps its taxes as they were when chosen (`snapshot`), so
changing a rate later never changes a document. A line gets the taxes chosen on
it, else its product's usual tax (`ProductTax`), else the document's. What each
tax comes to is worked out on the lines that have it (`work_out`) and stored as
the document's `DocumentTax` rows; plugins can split them first (the hook
"orders.document_taxes", e.g. GST into CGST and SGST).
"""

from collections import Counter
from decimal import Decimal

from core.hooks import TaxLine, pipe
from modules.orders.models import ZERO, ProductTax, TaxRate, money

USUAL, NO_TAX = "", "none"  # choices on a line, beside each rate


def snapshot(rates) -> list[dict]:
    """[{"name", "rate", "tax_rate"}] for TaxRates, dicts already in that form,
    or a document's stored taxes (a tax a plugin split is one rate again)."""
    found = {}
    for rate in rates:
        if isinstance(rate, dict):
            tax = {"name": rate["name"], "rate": str(rate["rate"]), "tax_rate": rate["tax_rate"]}
        elif isinstance(rate, TaxRate):
            tax = {"name": rate.name, "rate": str(rate.rate), "tax_rate": str(rate.pk)}
        else:  # a DocumentTax
            source = rate.tax_rate
            tax = {
                "name": source.name if source else rate.name,
                "rate": str(rate.rate),
                "tax_rate": str(source.pk) if source else None,
            }
            before = found.get(_which(tax))
            if source and before:
                tax["rate"] = str(Decimal(before["rate"]) + rate.rate)
        found[_which(tax)] = tax
    return list(found.values())


def _which(tax) -> str:
    """The tax, whatever its rate was at the time."""
    return tax.get("tax_rate") or tax["name"].casefold()


def same(one, other) -> bool:
    """The same taxes, even if a rate has changed since."""
    return {_which(tax) for tax in one} == {_which(tax) for tax in other}


def label(taxes) -> str:
    return " + ".join(tax["name"] for tax in taxes) or "No tax"


def usual(product_ids) -> dict[str, list[dict]]:
    """{product id: its usual taxes} for the products that have one set. A
    rate that has been switched off no longer counts."""
    ids = [str(pk) for pk in product_ids if pk]
    if not ids:
        return {}
    rows = ProductTax.objects.filter(product_id__in=ids).select_related("tax_rate")
    return {
        str(row.product_id): snapshot([row.tax_rate] if row.tax_rate_id else [])
        for row in rows
        if row.tax_rate_id is None or row.tax_rate.is_active
    }


def fill(lines: list[dict], rates) -> list[dict]:
    """The lines with their taxes decided: `rates` are the document's."""
    products = usual(line.get("product_id") for line in lines if line.get("taxes") is None)
    document = snapshot(rates)
    filled = []
    for line in lines:
        taxes = line.get("taxes")
        if taxes is None:
            taxes = products.get(str(line.get("product_id")), document)
        filled.append({**line, "taxes": snapshot(taxes)})
    return filled


def work_out(document, lines) -> list[TaxLine]:
    """What each tax comes to. `lines` are (amount, taxes) pairs. Plugins get
    their say when there's a `document`."""
    subtotal, groups = ZERO, {}
    for amount, taxes in lines:
        subtotal += amount
        for tax in taxes:
            key = (_which(tax), Decimal(tax["rate"]))
            if key not in groups:
                groups[key] = {"tax": tax, "base": ZERO}
            groups[key]["base"] += amount
    if not groups:
        found = []
    else:
        ids = [g["tax"]["tax_rate"] for g in groups.values() if g["tax"]["tax_rate"]]
        rates = {str(rate.pk): rate for rate in TaxRate.objects.filter(pk__in=ids)}
        found = [
            TaxLine(
                g["tax"]["name"],
                Decimal(g["tax"]["rate"]),
                rates.get(g["tax"]["tax_rate"]),
                base=g["base"],
            )
            for g in groups.values()
        ]
    if document is not None:
        found = pipe("orders.document_taxes", found, document=document)
    for line in found:
        if line.base is None:  # a plugin's own tax: on everything
            line.base = subtotal
        line.amount = money(line.base * Decimal(line.rate) / Decimal("100"))
    return found


# --- choosing them on a form --------------------------------------------------


def most_common(lines) -> list[dict]:
    """The taxes most of a document's lines have: the ones to show as the
    document's own when it's edited."""
    if not lines:
        return []
    keys = Counter(tuple(sorted(_which(tax) for tax in line.taxes)) for line in lines)
    top = keys.most_common(1)[0][0]
    return next(
        line.taxes for line in lines if tuple(sorted(_which(tax) for tax in line.taxes)) == top
    )


def line_choices(rates, document=None) -> dict[str, tuple[str, list | None]]:
    """What a line's tax can be: {key: (label, taxes)}; None means the usual.
    Taxes already on the document are kept even if switched off since."""
    found = {USUAL: ("Usual", None), NO_TAX: ("No tax", [])}
    for rate in rates:
        found[f"rate:{rate.pk}"] = (rate.name, snapshot([rate]))
    for line in document.lines.all() if document else ():
        if line.taxes and not any(same(line.taxes, taxes or []) for _, taxes in found.values()):
            found[f"line:{line.pk}"] = (label(line.taxes), line.taxes)
    return found


def line_choice(line, choices, document_taxes, usual_taxes) -> str:
    """The choice a stored line shows as: "Usual" when that gives its taxes."""
    if same(line.taxes, usual_taxes.get(str(line.product_id), document_taxes)):
        return USUAL
    for key, (_, taxes) in choices.items():
        if taxes is not None and same(line.taxes, taxes):
            return key
    return USUAL
