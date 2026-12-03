"""Postgres repeats the rules modules.orders.services keeps (nothing on SQLite).

Issued (or voided) invoices and bills:
- can't be deleted;
- keep their lines and taxes as they are;
- change only in what the app still changes after issuing: the amount paid
  (always the total of the payments, never more than the total), voiding
  (only with nothing paid; puts stock back, so `stock_applied` may go off),
  the last emailed / reminder times, and `created_by` cleared when a user is
  deleted. A void document changes no more.

Payments are never changed. They are added only to an issued invoice or
bill, and deleted only while it is issued (the app's "Delete payment"; a void
document keeps them).

Violations raise SQLSTATE 23001 (restrict_violation), which Django turns
into IntegrityError. Restoring a backup relaxes the rules for the table
owner only (dbaudit's orvel_rules_relaxed).
"""

from django.db import migrations

from dbaudit.operations import PostgresOnlySQL

DOCUMENT = """
CREATE FUNCTION orders_document_rules() RETURNS trigger
LANGUAGE plpgsql
SET search_path = __SCHEMA__, pg_catalog, pg_temp
AS $$
DECLARE
    what text;
    changed text[];
    allowed text[];
    paid numeric;
BEGIN
    IF orvel_rules_relaxed(TG_RELID) THEN
        RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
    END IF;
    IF OLD.kind NOT IN ('invoice', 'bill') OR OLD.status NOT IN ('issued', 'void') THEN
        RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
    END IF;
    what := initcap(OLD.kind) || ' ' || OLD.number;
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION '% has been issued, so it can''t be deleted. Void it instead.', what
            USING ERRCODE = 'restrict_violation';
    END IF;

    changed := orvel_changed_columns(to_jsonb(OLD), to_jsonb(NEW));
    allowed := CASE WHEN OLD.status = 'issued'
        THEN ARRAY['amount_paid', 'status', 'stock_applied', 'emailed_at', 'reminded_at',
                   'updated_at', 'created_by_id']
        ELSE ARRAY['updated_at', 'created_by_id'] END;
    IF NOT changed <@ allowed THEN
        RAISE EXCEPTION '% has been issued, so it can''t be changed (%).', what,
            array_to_string(ARRAY(SELECT unnest(changed) EXCEPT SELECT unnest(allowed)), ', ')
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.created_by_id IS DISTINCT FROM OLD.created_by_id AND NEW.created_by_id IS NOT NULL THEN
        RAISE EXCEPTION '% has been issued, so who made it can''t be changed.', what
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.status <> OLD.status AND (NEW.status <> 'void' OR OLD.amount_paid <> 0
                                     OR NEW.amount_paid <> 0) THEN
        RAISE EXCEPTION '% has been issued: it can only be voided, and only with nothing paid.',
            what USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.stock_applied <> OLD.stock_applied AND (NEW.status <> 'void' OR NEW.stock_applied) THEN
        RAISE EXCEPTION '% has been issued, so its stock can only go back by voiding it.', what
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.amount_paid <> OLD.amount_paid THEN
        SELECT coalesce(sum(amount), 0) INTO paid FROM orders_payment WHERE document_id = NEW.id;
        IF NEW.amount_paid <> paid OR NEW.amount_paid > NEW.total THEN
            RAISE EXCEPTION '%: the amount paid must be the total of its payments.', what
                USING ERRCODE = 'restrict_violation';
        END IF;
    END IF;
    RETURN NEW;
END
$$
"""

# Lines and taxes of an issued or void invoice or bill stay as they are.
PARTS = """
CREATE FUNCTION orders_document_part_rules() RETURNS trigger
LANGUAGE plpgsql
SET search_path = __SCHEMA__, pg_catalog, pg_temp
AS $$
DECLARE
    ids uuid[] := '{}';
    doc record;
BEGIN
    IF orvel_rules_relaxed(TG_RELID) THEN
        RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
    END IF;
    IF TG_OP IN ('UPDATE', 'DELETE') THEN
        ids := ids || OLD.document_id;
    END IF;
    IF TG_OP IN ('INSERT', 'UPDATE') THEN
        ids := ids || NEW.document_id;
    END IF;
    SELECT kind, number INTO doc FROM orders_document
    WHERE id = ANY (ids) AND kind IN ('invoice', 'bill') AND status IN ('issued', 'void')
    LIMIT 1;
    IF FOUND THEN
        RAISE EXCEPTION '% % has been issued, so its lines and taxes can''t be changed.',
            initcap(doc.kind), doc.number USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
END
$$
"""

PAYMENT = """
CREATE FUNCTION orders_payment_rules() RETURNS trigger
LANGUAGE plpgsql
SET search_path = __SCHEMA__, pg_catalog, pg_temp
AS $$
DECLARE
    doc record;
BEGIN
    IF orvel_rules_relaxed(TG_RELID) THEN
        RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
    END IF;
    IF TG_OP = 'UPDATE' THEN
        RAISE EXCEPTION 'Payments can''t be changed.' USING ERRCODE = 'restrict_violation';
    END IF;
    SELECT kind, status, number INTO doc FROM orders_document
    WHERE id = CASE WHEN TG_OP = 'DELETE' THEN OLD.document_id ELSE NEW.document_id END;
    IF NOT FOUND OR doc.kind NOT IN ('invoice', 'bill') OR doc.status <> 'issued' THEN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'Payments can only be deleted from an issued invoice or bill.'
                USING ERRCODE = 'restrict_violation';
        END IF;
        RAISE EXCEPTION 'Payments can only be recorded for an issued invoice or bill.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
END
$$
"""

TRIGGERS = [
    "CREATE TRIGGER orders_document_rules BEFORE UPDATE OR DELETE ON orders_document "
    "FOR EACH ROW EXECUTE FUNCTION orders_document_rules()",
    "CREATE TRIGGER orders_documentline_rules BEFORE INSERT OR UPDATE OR DELETE "
    "ON orders_documentline FOR EACH ROW EXECUTE FUNCTION orders_document_part_rules()",
    "CREATE TRIGGER orders_documenttax_rules BEFORE INSERT OR UPDATE OR DELETE "
    "ON orders_documenttax FOR EACH ROW EXECUTE FUNCTION orders_document_part_rules()",
    "CREATE TRIGGER orders_payment_rules BEFORE INSERT OR UPDATE OR DELETE ON orders_payment "
    "FOR EACH ROW EXECUTE FUNCTION orders_payment_rules()",
]

REVERSE = [
    "DROP FUNCTION IF EXISTS orders_payment_rules() CASCADE",
    "DROP FUNCTION IF EXISTS orders_document_part_rules() CASCADE",
    "DROP FUNCTION IF EXISTS orders_document_rules() CASCADE",
]


class Migration(migrations.Migration):
    dependencies = [
        ("orders", "0003_recurring"),
        ("dbaudit", "0001_initial"),
    ]

    operations = [PostgresOnlySQL([DOCUMENT, PARTS, PAYMENT, *TRIGGERS], reverse_sql=REVERSE)]
