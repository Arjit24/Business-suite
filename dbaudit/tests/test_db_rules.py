"""The business rules Postgres keeps by itself (migrations 0004/0002/0002_db_rules).

Each test runs raw SQL, as someone with a database login could, and checks
Postgres refuses it, next to the app flows that must keep working.
"""

import io
from decimal import Decimal

import pytest
from django.db import IntegrityError, ProgrammingError, connection, transaction

from contacts import services as contacts
from core import backup
from core.models import BusinessProfile, User
from core.modules import enable
from modules.inventory import services as stock
from modules.inventory.models import Product, StockLevel, StockMovement
from modules.orders import services as orders
from modules.orders.models import Document, Kind, Payment, TaxRate
from modules.projects import services as projects
from modules.projects.models import Project, Task, TimeEntry

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.skipif(connection.vendor != "postgresql", reason="Postgres-only rules"),
]
D = Decimal
LINE = {"description": "Work", "quantity": 1, "unit_price": "5"}


def sql(statement, params=()):
    with connection.cursor() as cursor:
        cursor.execute(statement, params)
        return cursor.rowcount


def refused(statement, params=(), match=None):
    """The statement fails, and the test's transaction carries on."""
    with pytest.raises(IntegrityError, match=match), transaction.atomic():
        sql(statement, params)


@pytest.fixture(autouse=True)
def modules_on():
    for key in ("contacts", "orders", "inventory", "projects"):
        enable(key)
    profile = BusinessProfile.get()
    profile.name, profile.currency = "Asha Tea House", "EUR"
    profile.save()


@pytest.fixture
def customer():
    return contacts.create_contact(kind="company", name="Acme Traders", is_customer=True)


@pytest.fixture
def tea():
    product = Product.objects.create(sku="TEA", name="Assam tea", sale_price=D("10"))
    stock.receive(product, 20)
    return product


@pytest.fixture
def invoice(customer, tea):
    vat = TaxRate.objects.create(name="VAT", rate=D("20"))
    draft = orders.create_document(
        Kind.INVOICE,
        contact=customer,
        lines=[{"product_id": tea.pk, "description": "Tea", "quantity": 2, "unit_price": "10"}],
        taxes=[vat],
    )
    return orders.issue(draft)


def reload(obj):
    return type(obj).objects.get(pk=obj.pk)


# --- issued invoices and bills ------------------------------------------------


def test_issued_invoice_cant_be_rewritten(invoice):
    pk = invoice.pk
    refused("UPDATE orders_document SET total = 1 WHERE id = %s", [pk], "can't be changed")
    refused("UPDATE orders_document SET notes = 'x' WHERE id = %s", [pk], r"\(notes\)")
    refused("UPDATE orders_document SET status = 'draft' WHERE id = %s", [pk], "only be voided")
    refused("UPDATE orders_document SET stock_applied = false WHERE id = %s", [pk], "stock")
    refused("UPDATE orders_document SET amount_paid = total WHERE id = %s", [pk], "payments")
    refused("DELETE FROM orders_document WHERE id = %s", [pk], "can't be deleted")
    assert reload(invoice).total == D("24.00")


def test_issued_invoice_keeps_its_lines_and_taxes(invoice):
    pk = invoice.pk
    line = invoice.lines.get()
    refused("UPDATE orders_documentline SET unit_price = 1 WHERE id = %s", [line.pk], "lines")
    refused("DELETE FROM orders_documentline WHERE document_id = %s", [pk], "lines")
    refused("UPDATE orders_documenttax SET rate = 0 WHERE document_id = %s", [pk], "taxes")
    refused("DELETE FROM orders_documenttax WHERE document_id = %s", [pk], "taxes")
    refused(
        "INSERT INTO orders_documentline (id, created_at, updated_at, document_id, position, "
        "sku, description, quantity, unit, unit_price, discount_percent, amount, "
        "quantity_received) VALUES (gen_random_uuid(), now(), now(), %s, 9, '', 'Extra', 1, '', "
        "5, 0, 5, 0)",
        [pk],
        "lines",
    )


def test_payments_voiding_and_emails_still_work(invoice):
    payment = orders.record_payment(invoice, amount="10")
    assert reload(invoice).amount_paid == D("10.00")
    refused("UPDATE orders_payment SET amount = 24 WHERE id = %s", [payment.pk], "can't be changed")
    refused(
        "UPDATE orders_document SET status = 'void' WHERE id = %s", [invoice.pk], "nothing paid"
    )
    Document.objects.filter(pk=invoice.pk).update(emailed_at="2026-12-01T10:00Z")
    orders.delete_payment(payment)
    voided = orders.void(reload(invoice))
    assert voided.status == "void" and not voided.stock_applied
    assert stock.on_hand(Product.objects.get()) == 20
    # A void invoice changes no more, and takes no payments.
    refused(
        "UPDATE orders_document SET emailed_at = now() WHERE id = %s", [invoice.pk], "emailed_at"
    )
    with (
        pytest.raises(IntegrityError, match="issued invoice, bill or credit"),
        transaction.atomic(),
    ):
        Payment.objects.create(document=voided, amount=D("1"))


def test_payment_needs_an_issued_invoice_or_bill(customer):
    draft = orders.create_document(Kind.INVOICE, contact=customer, lines=[LINE])
    with (
        pytest.raises(IntegrityError, match="issued invoice, bill or credit"),
        transaction.atomic(),
    ):
        Payment.objects.create(document=draft, amount=D("1"))


def test_issued_credit_note_is_locked_and_the_credit_must_match(invoice):
    note = orders.issue(orders.convert(invoice, Kind.CREDIT_NOTE))
    assert reload(invoice).amount_credited == D("24.00")
    refused("UPDATE orders_document SET total = 1 WHERE id = %s", [note.pk], "Credit Note CN-0001")
    refused("UPDATE orders_document SET amount_credited = 0 WHERE id = %s", [note.pk], "changed")
    refused("DELETE FROM orders_documentline WHERE document_id = %s", [note.pk], "lines")
    refused(
        "UPDATE orders_document SET amount_credited = 5 WHERE id = %s", [invoice.pk], "credited"
    )
    refused(
        "UPDATE orders_document SET status = 'void' WHERE id = %s", [invoice.pk], "only be voided"
    )
    orders.void(note)
    assert reload(invoice).amount_credited == 0
    assert orders.void(reload(invoice)).status == "void"


def test_refunds_are_payments_on_a_credit_note(invoice):
    orders.record_payment(invoice, amount="24")
    note = orders.issue(orders.convert(reload(invoice), Kind.CREDIT_NOTE))
    orders.record_payment(note, amount="24")
    assert reload(note).balance == 0
    refused("UPDATE orders_document SET status = 'void' WHERE id = %s", [note.pk], "nothing paid")


def test_drafts_and_other_kinds_stay_editable(customer):
    draft = orders.create_document(Kind.INVOICE, contact=customer, lines=[LINE])
    quote = orders.create_document(Kind.QUOTE, contact=customer, lines=[LINE])
    accepted = orders.accept(quote)
    assert sql("UPDATE orders_document SET notes = 'ok' WHERE id = %s", [draft.pk]) == 1
    assert sql("UPDATE orders_document SET notes = 'ok' WHERE id = %s", [accepted.pk]) == 1
    sql("DELETE FROM orders_documentline WHERE document_id = %s", [draft.pk])
    assert sql("DELETE FROM orders_document WHERE id = %s", [draft.pk]) == 1


def test_recorded_bill_is_locked_too(tea):
    supplier = contacts.create_contact(kind="company", name="Leaf Co", is_vendor=True)
    bill = orders.issue(
        orders.create_document(
            Kind.BILL,
            contact=supplier,
            lines=[{"product_id": tea.pk, "description": "Tea", "quantity": 1, "unit_price": "6"}],
        )
    )
    refused("UPDATE orders_document SET total = 0 WHERE id = %s", [bill.pk], "Bill")


# --- stock ----------------------------------------------------------------------


def test_stock_movements_are_insert_only(tea):
    movement = StockMovement.objects.filter(product=tea).first()
    refused(
        "UPDATE inventory_stockmovement SET quantity = 99 WHERE id = %s", [movement.pk], "changed"
    )
    refused("DELETE FROM inventory_stockmovement WHERE id = %s", [movement.pk], "deleted")


def test_stock_cant_go_below_zero(tea):
    level = StockLevel.objects.get(product=tea)
    refused("UPDATE inventory_stocklevel SET quantity = -1 WHERE id = %s", [level.pk], "negative")
    stock.issue(tea, 20)  # down to exactly zero is fine
    assert stock.on_hand(tea) == 0


# --- time on invoices -----------------------------------------------------------


@pytest.fixture
def invoiced_time(customer):
    user = User.objects.create_user("asha")
    project = projects.save_project(Project(name="Website", contact=customer, hourly_rate=D("80")))
    design = projects.save_task(Task(project=project, title="Design"))
    projects.log_time(user=user, project=project, hours=2, task=design)
    projects.invoice_time(project, user=user)
    open_entry = projects.log_time(user=user, project=project, hours=1)
    return TimeEntry.objects.get(invoice_id__isnull=False), open_entry, design


def test_invoiced_time_is_locked(invoiced_time):
    entry, open_entry, _task = invoiced_time
    refused("UPDATE projects_timeentry SET hours = 9 WHERE id = %s", [entry.pk], "changed")
    refused("UPDATE projects_timeentry SET invoice_id = NULL WHERE id = %s", [entry.pk], "changed")
    refused("DELETE FROM projects_timeentry WHERE id = %s", [entry.pk], "deleted")
    assert sql("UPDATE projects_timeentry SET hours = 2 WHERE id = %s", [open_entry.pk]) == 1


def test_deleting_a_task_keeps_its_invoiced_time(invoiced_time):
    entry, _open_entry, design = invoiced_time
    design.delete()
    assert reload(entry).task_id is None and reload(entry).hours == D("2")


# --- restoring a backup -----------------------------------------------------------


def test_rules_relax_only_for_the_owner_while_restoring(invoice):
    line = invoice.lines.get()
    with transaction.atomic():
        sql("SET LOCAL orvel.restoring = 'on'")
        assert sql("UPDATE orders_documentline SET position = 5 WHERE id = %s", [line.pk]) == 1
        sql("SET LOCAL orvel.restoring = 'off'")
    refused("UPDATE orders_documentline SET position = 6 WHERE id = %s", [line.pk])
    # A login that doesn't own the tables can't use the switch.
    sql("CREATE ROLE orvel_test_staff NOLOGIN")
    sql("GRANT SELECT, UPDATE ON orders_document, orders_documentline TO orvel_test_staff")
    with pytest.raises(IntegrityError, match="lines"), transaction.atomic():
        sql("SET LOCAL orvel.restoring = 'on'")
        sql("SET LOCAL ROLE orvel_test_staff")
        sql("UPDATE orders_documentline SET position = 7 WHERE id = %s", [line.pk])


def test_restore_loads_issued_invoices_and_keeps_the_rules(invoice, invoiced_time):
    orders.record_payment(invoice, amount="5")
    saved = io.BytesIO()
    backup.write_backup(saved)
    saved.seek(0)
    log_before = sql("SELECT 1 FROM dbaudit_change")

    backup.restore(saved)

    restored = reload(invoice)
    assert (restored.status, restored.amount_paid, restored.lines.count()) == ("issued", D("5"), 1)
    refused("UPDATE orders_document SET total = 0 WHERE id = %s", [invoice.pk], "can't be changed")
    # The change log isn't in backups, so a restore adds to it and empties nothing.
    assert sql("SELECT 1 FROM dbaudit_change") > log_before


def test_rules_work_for_a_staff_login_with_rights(invoice, customer):
    sql("CREATE ROLE orvel_test_staff NOLOGIN")
    sql("GRANT SELECT, UPDATE, DELETE ON orders_document, orders_payment TO orvel_test_staff")
    draft = orders.create_document(Kind.INVOICE, contact=customer, lines=[LINE])
    with transaction.atomic():
        sql("SET LOCAL ROLE orvel_test_staff")
        assert sql("UPDATE orders_document SET notes = 'x' WHERE id = %s", [draft.pk]) == 1
        refused("UPDATE orders_document SET total = 0 WHERE id = %s", [invoice.pk])
    with pytest.raises(ProgrammingError), transaction.atomic():
        sql("SET LOCAL ROLE orvel_test_staff")
        sql("SELECT count(*) FROM dbaudit_change")  # the log is not theirs to read
