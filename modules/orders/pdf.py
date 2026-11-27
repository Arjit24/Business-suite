"""A printable PDF of a document (quote, invoice, purchase order…), made with ReportLab.

Uses the PDF standard fonts, so it needs nothing installed and works offline.
Those fonts cover Western European text; other scripts need an embedded font
(a later plugin can register one).
"""

import io
from decimal import Decimal
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from core.models import BusinessProfile
from modules.orders.models import Kind

TITLES = {
    Kind.QUOTE: "Quote",
    Kind.ORDER: "Order confirmation",
    Kind.INVOICE: "Invoice",
    Kind.PURCHASE_ORDER: "Purchase order",
    Kind.BILL: "Bill",
}


def _qty(value: Decimal) -> str:
    return f"{value.normalize():f}"


def _text(value) -> str:
    """Escape for ReportLab's mini-markup and keep line breaks."""
    return escape(str(value or "")).replace("\n", "<br/>")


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


def render(document) -> bytes:
    profile = BusinessProfile.get()
    buffer = io.BytesIO()
    pdf = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=18 * mm,
        bottomMargin=18 * mm,
        title=f"{TITLES[document.kind]} {document.number}",
        author=profile.name,
    )
    styles = getSampleStyleSheet()
    body = styles["BodyText"]
    small = ParagraphStyle("small", parent=body, fontSize=8.5, leading=11)
    right = ParagraphStyle("right", parent=body, alignment=TA_RIGHT)
    title = ParagraphStyle("title", parent=styles["Title"], alignment=TA_RIGHT, fontSize=20)
    currency = document.currency

    story = []
    head = Table(
        [
            [
                Paragraph(_business_block(profile), body),
                Paragraph(
                    f"{TITLES[document.kind]}<br/><font size=12>{_text(document.number)}</font>",
                    title,
                ),
            ]
        ],
        colWidths=["55%", "45%"],
    )
    head.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story += [head, Spacer(1, 8 * mm)]

    party = "Bill to" if document.is_sale else "Supplier"
    facts = [f"Date: {document.issue_date:%Y-%m-%d}"]
    if document.due_date:
        facts.append(f"{document.date_label}: {document.due_date:%Y-%m-%d}")
    if document.reference:
        facts.append(f"Reference: {_text(document.reference)}")
    if document.source_id:
        facts.append(f"From: {_text(document.source)}")
    who = Table(
        [
            [
                Paragraph(
                    f"<b>{party}</b><br/>{_text(document.contact_name)}<br/>"
                    f"{_text(document.contact_address)}",
                    body,
                ),
                Paragraph("<br/>".join(facts), right),
            ]
        ],
        colWidths=["55%", "45%"],
    )
    who.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story += [who, Spacer(1, 6 * mm)]

    rows = [["Item", "Qty", "Price", "Disc.", f"Amount ({currency})" if currency else "Amount"]]
    for line in document.lines.all():
        item = _text(line.description)
        if line.sku:
            item = f"<font size=8 color='#555555'>{_text(line.sku)}</font><br/>{item}"
        rows.append(
            [
                Paragraph(item, body),
                f"{_qty(line.quantity)} {line.unit}".strip(),
                f"{line.unit_price}",
                f"{_qty(line.discount_percent)}%" if line.discount_percent else "",
                f"{line.amount}",
            ]
        )
    first_total = len(rows)
    rows.append(["", "", "", "Subtotal", f"{document.subtotal}"])
    for tax in document.taxes.all():
        rows.append(["", "", "", f"{tax.name} {_qty(tax.rate)}%", f"{tax.amount}"])
    rows.append(["", "", "", "Total", f"{document.total} {currency}".strip()])
    if document.is_payable and document.amount_paid:
        rows.append(["", "", "", "Paid", f"{document.amount_paid}"])
        rows.append(["", "", "", "Still owed", f"{document.balance} {currency}".strip()])

    table = Table(rows, colWidths=[None, 22 * mm, 24 * mm, 26 * mm, 30 * mm], repeatRows=1)
    table.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("LINEBELOW", (0, 0), (-1, 0), 0.8, colors.black),
                ("LINEBELOW", (0, 1), (-1, first_total - 1), 0.25, colors.lightgrey),
                ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LINEABOVE", (3, first_total), (-1, first_total), 0.8, colors.black),
                ("FONTNAME", (3, -1), (-1, -1), "Helvetica-Bold"),
            ]
        )
    )
    story += [table, Spacer(1, 8 * mm)]

    if document.terms:
        story += [Paragraph(f"<b>Terms</b><br/>{_text(document.terms)}", body), Spacer(1, 3 * mm)]
    if document.notes:
        story += [Paragraph(_text(document.notes), body)]
    story += [Spacer(1, 6 * mm), Paragraph(f"{_text(profile.name)} · {document}", small)]

    pdf.build(story)
    return buffer.getvalue()
