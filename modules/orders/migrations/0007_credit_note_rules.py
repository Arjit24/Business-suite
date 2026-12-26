"""The database's rules on issued documents (0004_db_rules), now with credit notes
(Postgres only).

Credit notes follow the same rules as invoices and bills: once issued they keep
their lines and amounts, can only be voided with nothing refunded, and take
payments (refunds). An issued invoice's `amount_credited` may change, but only to
what its issued credit notes took off it, and payments and credit together never
pass its total. An invoice with credit on it can't be voided.
"""

from importlib import import_module

from django.db import migrations

from dbaudit.operations import PostgresOnlySQL

before = import_module("modules.orders.migrations.0004_db_rules")


def _replacing(sql: str) -> str:
    return sql.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)


def _changed(sql: str, *changes) -> str:
    for old, new in changes:
        assert sql.count(old) == 1, old  # noqa: S101 (0004 is fixed; a typo here must not pass)
        sql = sql.replace(old, new)
    return _replacing(sql)


KINDS = "('invoice', 'credit_note', 'bill')"
WHAT = "initcap(replace({}, '_', ' '))"

DOCUMENT = _changed(
    before.DOCUMENT,
    ("    paid numeric;\n", "    paid numeric;\n    credited numeric;\n"),
    ("OLD.kind NOT IN ('invoice', 'bill')", f"OLD.kind NOT IN {KINDS}"),
    ("initcap(OLD.kind)", WHAT.format("OLD.kind")),
    (
        "        ELSE ARRAY['updated_at', 'created_by_id'] END;\n",
        "        ELSE ARRAY['updated_at', 'created_by_id'] END;\n"
        "    IF OLD.status = 'issued' AND OLD.kind = 'invoice' THEN\n"
        "        allowed := allowed || 'amount_credited'::text;\n"
        "    END IF;\n",
    ),
    (
        "                                     OR NEW.amount_paid <> 0) THEN\n",
        "                                     OR NEW.amount_paid <> 0\n"
        "                                     OR (OLD.kind <> 'credit_note'\n"
        "                                         AND NEW.amount_credited <> 0)) THEN\n",
    ),
    (
        "NEW.amount_paid <> paid OR NEW.amount_paid > NEW.total THEN",
        "NEW.amount_paid <> paid OR NEW.amount_paid + NEW.amount_credited > NEW.total THEN",
    ),
    (
        "    RETURN NEW;\nEND\n",
        "    IF NEW.amount_credited <> OLD.amount_credited THEN\n"
        "        SELECT coalesce(sum(amount_credited), 0) INTO credited FROM orders_document\n"
        "        WHERE source_id = NEW.id AND kind = 'credit_note' AND status = 'issued';\n"
        "        IF NEW.amount_credited <> credited\n"
        "           OR NEW.amount_paid + NEW.amount_credited > NEW.total THEN\n"
        "            RAISE EXCEPTION '%: the amount credited must be what its credit notes"
        " took off.',\n"
        "                what USING ERRCODE = 'restrict_violation';\n"
        "        END IF;\n"
        "    END IF;\n"
        "    RETURN NEW;\nEND\n",
    ),
)

PARTS = _changed(
    before.PARTS,
    ("kind IN ('invoice', 'bill')", f"kind IN {KINDS}"),
    ("initcap(doc.kind)", WHAT.format("doc.kind")),
)

PAYMENT = _changed(
    before.PAYMENT,
    ("doc.kind NOT IN ('invoice', 'bill')", f"doc.kind NOT IN {KINDS}"),
    (
        "deleted from an issued invoice or bill.",
        "deleted from an issued invoice, bill or credit note.",
    ),
    (
        "recorded for an issued invoice or bill.",
        "recorded for an issued invoice, bill or credit note.",
    ),
)

REVERSE = [_replacing(sql) for sql in (before.DOCUMENT, before.PARTS, before.PAYMENT)]


class Migration(migrations.Migration):
    dependencies = [("orders", "0006_fill_line_taxes")]

    operations = [PostgresOnlySQL([DOCUMENT, PARTS, PAYMENT], reverse_sql=REVERSE)]
