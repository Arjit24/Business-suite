"""A printable PDF of a document (quote, invoice, purchase order…), made with ReportLab.

Uses the fonts embedded in core/fonts (core.pdf), so it needs nothing
installed, works offline, and prints ₹ and the main Indian scripts.
"""

import io
from decimal import Decimal

from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from core import logo
from core import pdf as fonts
from core.models import BusinessProfile
from core.money import group
from modules.orders.models import Kind, rate_label

TITLES = {
    Kind.QUOTE: "Quote",
    Kind.ORDER: "Order confirmation",
    Kind.INVOICE: "Invoice",
    Kind.CREDIT_NOTE: "Credit note",
    Kind.PURCHASE_ORDER: "Purchase order",
    Kind.BILL: "Bill",
}


def _qty(value: Decimal) -> str:
    return f"{value.normalize():f}"


def _text(value) -> str:
    """Escape for ReportLab's mini-markup, keep line breaks, pick script fonts."""
    return fonts.text(value)


def _business_block(profile) -> str:
    lines = [f"<b>{_text(profile.legal_name or profile.name)}</b>"]
    for value in (profile.address_line1, profile.address_line2):
        if value:
            lines.append(_text(value))
    city = " ".join(v for v in (profile.postal_code, profile.city) if v)
    if profile.region:
        city = f"{city}, {profile.region}" if city else profile.region
    for value in (city, profile.country, profile.email, profile.phone):
        if value:
            lines.append(_text(value))
    return "<br/>".join(lines)


LOGO_BOX = (45 * mm, 20 * mm)  # the most room the business's logo takes (width, height)


def _logo(profile):
    """The business's logo as a flowable sized to fit LOGO_BOX, or None."""
    data = logo.as_bytes(profile)
    if not data:
        return None
    try:
        from reportlab.lib.utils import ImageReader

        width, height = ImageReader(io.BytesIO(data)).getSize()
    except (OSError, ValueError):
        return None
    scale = min(LOGO_BOX[0] / width, LOGO_BOX[1] / height)
    image = Image(io.BytesIO(data), width=width * scale, height=height * scale)
    image.hAlign = "LEFT"
    return image


def render(document) -> bytes:
    return fonts.build(lambda styles: _render(document, styles))


def _extras(document) -> dict:
    """What plugins add to the PDF (hook "orders.pdf"), merged."""
    from core.hooks import collect

    merged = {"title": "", "seller_lines": [], "buyer_lines": [], "columns": [], "notes": []}
    for extra in collect("orders.pdf", document):
        merged["title"] = extra.get("title") or merged["title"]
        for key in ("seller_lines", "buyer_lines", "columns", "notes"):
            merged[key] += list(extra.get(key, []))
    return merged


def _render(document, styles) -> bytes:
    profile = BusinessProfile.get()
    extras = _extras(document)
    heading = extras["title"] or TITLES[document.kind]
    buffer = io.BytesIO()
    pdf = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=18 * mm,
        bottomMargin=18 * mm,
        title=f"{heading} {document.number_label}",
        author=profile.name,
    )
    body = styles["body"]
    small = styles["small"]
    right = ParagraphStyle("right", parent=body, alignment=TA_RIGHT)
    title = ParagraphStyle("title-right", parent=styles["title"], alignment=TA_RIGHT)
    currency = document.currency

    def amount(value) -> str:
        return group(value, currency)

    story = []
    mark = _logo(profile)
    if mark is not None:
        story += [mark, Spacer(1, 4 * mm)]
    head = Table(
        [
            [
                Paragraph(
                    "<br/>".join([_business_block(profile), *map(_text, extras["seller_lines"])]),
                    body,
                ),
                Paragraph(
                    f"{_text(heading)}<br/><font size=12>{_text(document.number_label)}</font>",
                    title,
                ),
            ]
        ],
        colWidths=["55%", "45%"],
    )
    head.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story += [head, Spacer(1, 8 * mm)]

    party = "Bill to" if document.is_sale else "Supplier"
    if document.is_credit:
        party = "Credit to"
    facts = [f"Date: {document.issue_date:%Y-%m-%d}"]
    if document.due_date:
        facts.append(f"{document.date_label}: {document.due_date:%Y-%m-%d}")
    if document.reference:
        facts.append(f"Reference: {_text(document.reference)}")
    if document.is_credit:  # tax rules ask for the invoice's number and date
        invoice = document.source
        facts.append(f"For: {_text(invoice)} of {invoice.issue_date:%Y-%m-%d}")
    elif document.source_id and document.source.number:
        facts.append(f"From: {_text(document.source)}")
    who = Table(
        [
            [
                Paragraph(
                    f"<b>{party}</b><br/>{_text(document.contact_name)}<br/>"
                    f"{_text(document.contact_address)}"
                    + "".join(f"<br/>{_text(line)}" for line in extras["buyer_lines"]),
                    body,
                ),
                Paragraph("<br/>".join(facts), right),
            ]
        ],
        colWidths=["55%", "45%"],
    )
    who.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story += [who, Spacer(1, 6 * mm)]

    lines = list(document.lines.all())
    extra_columns = list(extras["columns"])
    if any(line.taxes for line in lines):
        extra_columns.append(("Tax", lambda line: line.tax_label))
    rows = [
        [
            "Item",
            *(heading for heading, _ in extra_columns),
            "Qty",
            "Price",
            "Disc.",
            f"Amount ({currency})" if currency else "Amount",
        ]
    ]
    for line in lines:
        item = _text(line.description)
        if line.sku:
            item = f"<font size=8 color='#555555'>{_text(line.sku)}</font><br/>{item}"
        rows.append(
            [
                Paragraph(item, body),
                *(value(line) or "" for _, value in extra_columns),
                f"{_qty(line.quantity)} {line.unit}".strip(),
                amount(line.unit_price),
                f"{_qty(line.discount_percent)}%" if line.discount_percent else "",
                amount(line.amount),
            ]
        )
    first_total = len(rows)
    pad = [""] * (3 + len(extra_columns))
    label = len(pad)  # the column the total labels are in
    taxes = list(document.taxes.all())
    mixed = any(tax.base != document.subtotal for tax in taxes)  # say what each is on
    rows.append([*pad, "Subtotal", amount(document.subtotal)])
    for tax in taxes:
        name = rate_label(tax.name, tax.rate)
        rows.append([*pad, f"{name} on {amount(tax.base)}" if mixed else name, amount(tax.amount)])
    rows.append([*pad, "Total", f"{amount(document.total)} {currency}".strip()])
    if document.is_payable and (document.amount_paid or document.amount_credited):
        if document.is_credit:
            taken = (f"Off {document.source.number}", "Refunded", "Still to refund")
        else:
            taken = ("Credited", "Paid", "Still owed")
        for name, value in ((taken[0], document.amount_credited), (taken[1], document.amount_paid)):
            if value:
                rows.append([*pad, name, amount(value)])
        rows.append([*pad, taken[2], f"{amount(document.balance)} {currency}".strip()])

    widths = [None, *([18 * mm] * len(extra_columns)), 20 * mm, 24 * mm, 22 * mm, 32 * mm]
    table = Table(rows, colWidths=widths, repeatRows=1)
    table.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, -1), fonts.BASE),
                ("FONTNAME", (0, 0), (-1, 0), fonts.BOLD),
                ("LINEBELOW", (0, 0), (-1, 0), 0.8, colors.black),
                ("LINEBELOW", (0, 1), (-1, first_total - 1), 0.25, colors.lightgrey),
                ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LINEABOVE", (label, first_total), (-1, first_total), 0.8, colors.black),
                ("FONTNAME", (label, -1), (-1, -1), fonts.BOLD),
            ]
        )
    )
    story += [table, Spacer(1, 8 * mm)]

    if document.terms:
        story += [Paragraph(f"<b>Terms</b><br/>{_text(document.terms)}", body), Spacer(1, 3 * mm)]
    if document.notes:
        story += [Paragraph(_text(document.notes), body)]
    for note in extras["notes"]:
        story += [Spacer(1, 2 * mm), Paragraph(_text(note), body)]
    story += [Spacer(1, 6 * mm), Paragraph(f"{_text(profile.name)} · {document}", small)]

    pdf.build(story)
    return buffer.getvalue()
