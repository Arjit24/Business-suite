"""Documents made before taxes were kept per line: put each document's taxes on
its lines, and link the lines of bills to the purchase order lines they came from.

A tax a plugin had split (GST 18% stored as CGST 9% and SGST 9%) goes back on
the lines as the one rate it came from. Totals don't change.
"""

from decimal import Decimal

from django.db import migrations


def _source_taxes(rows):
    """[{"name", "rate", "tax_rate"}] from a document's stored taxes."""
    found = {}
    for row in rows:
        key = str(row.tax_rate_id) if row.tax_rate_id else f"{row.name}|{row.rate}"
        if key in found:
            found[key]["rate"] += row.rate
            found[key]["split"] = True
        else:
            found[key] = {"name": row.name, "rate": row.rate, "row": row, "split": False}
    taxes = []
    for tax in found.values():
        rate = tax["row"].tax_rate
        gst = tax["split"] or tax["name"] in ("IGST", "CGST", "SGST", "UTGST")
        taxes.append(
            {
                "name": rate.name if rate and gst else tax["name"],
                "rate": str(Decimal(tax["rate"])),
                "tax_rate": str(rate.pk) if rate else None,
            }
        )
    return taxes


def fill(apps, schema_editor):
    connection = schema_editor.connection
    db = connection.alias
    Document = apps.get_model("orders", "Document")
    DocumentLine = apps.get_model("orders", "DocumentLine")
    DocumentTax = apps.get_model("orders", "DocumentTax")
    if connection.vendor == "postgresql":  # issued invoices are locked (0004_db_rules)
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('orvel.restoring', 'on', true)")

    taxes = {}
    for row in DocumentTax.objects.using(db).select_related("tax_rate").order_by("position"):
        taxes.setdefault(row.document_id, []).append(row)
    subtotals = dict(
        Document.objects.using(db).filter(pk__in=list(taxes)).values_list("pk", "subtotal")
    )
    for document_id, rows in taxes.items():
        DocumentLine.objects.using(db).filter(document_id=document_id).update(
            taxes=_source_taxes(rows)
        )
        DocumentTax.objects.using(db).filter(document_id=document_id).update(
            base=subtotals[document_id]
        )

    bills = Document.objects.using(db).filter(kind="bill", source__kind="purchase_order")
    for bill in bills:
        ordered = list(DocumentLine.objects.using(db).filter(document_id=bill.source_id))
        for line in DocumentLine.objects.using(db).filter(document_id=bill.pk):
            match = next(
                (
                    o
                    for o in ordered
                    if o.product_id == line.product_id
                    and (line.product_id or o.description == line.description)
                ),
                None,
            )
            if match is not None:
                ordered.remove(match)
                DocumentLine.objects.using(db).filter(pk=line.pk).update(from_line=match.pk)

    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('orvel.restoring', 'off', true)")


class Migration(migrations.Migration):
    dependencies = [("orders", "0005_line_taxes_and_credit_notes")]

    operations = [migrations.RunPython(fill, migrations.RunPython.noop)]
