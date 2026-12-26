"""Stock leaves once per sale, purchase orders are billed delivery by delivery,
taxes are per line, and credit notes undo all or part of an invoice."""

from decimal import Decimal
from importlib import import_module
from types import SimpleNamespace

import pytest
from django.apps import apps
from django.db import connection
from django.utils import timezone

from contacts import services as contacts
from core.backup import _relax_database_rules
from core.models import BusinessProfile, User
from core.modules import enable
from core.roles import Role, assign_role
from modules.inventory import services as stock
from modules.inventory.models import Product
from modules.orders import pdf, services
from modules.orders.models import (
    Document,
    DocumentLine,
    DocumentTax,
    Kind,
    ProductTax,
    Status,
    TaxRate,
)

pytestmark = pytest.mark.django_db
D = Decimal


@pytest.fixture(autouse=True)
def modules_on():
    for key in ("contacts", "orders", "inventory"):
        enable(key)
    profile = BusinessProfile.get()
    profile.name, profile.currency = "Asha Tea House", "EUR"
    profile.save()


@pytest.fixture
def customer():
    return contacts.create_contact(kind="company", name="Acme Traders", is_customer=True)


@pytest.fixture
def supplier():
    return contacts.create_contact(kind="company", name="Leaf Co", is_vendor=True)


@pytest.fixture
def tea():
    product = Product.objects.create(
        sku="TEA", name="Assam tea", unit="box", sale_price=D("10"), cost_price=D("6")
    )
    stock.receive(product, 100)
    return product


@pytest.fixture
def cups():
    product = Product.objects.create(sku="CUP", name="Cups", sale_price=D("20"), cost_price=D("12"))
    stock.receive(product, 100)
    return product


@pytest.fixture
def low():
    return TaxRate.objects.create(name="Low", rate=D("5"))


@pytest.fixture
def high():
    return TaxRate.objects.create(name="High", rate=D("18"))


def of(product, quantity=10, **extra):
    return {"product_id": product.pk, "quantity": quantity, **extra}


def make(kind, contact, *lines, taxes=(), **fields):
    return services.create_document(
        kind, contact=contact, lines=list(lines), taxes=list(taxes), **fields
    )


def fresh(document):
    return Document.objects.get(pk=document.pk)


def signed_in(client, role=Role.MANAGER):
    user = User.objects.create_user(f"user-{role.name.lower()}")
    assign_role(user, role)
    client.force_login(user)
    return user


# --- stock leaves once per sale -----------------------------------------------


@pytest.mark.parametrize("first", ["invoice", "order"])
def test_goods_leave_once_whichever_comes_first(customer, tea, first):
    order = make(Kind.ORDER, customer, of(tea))
    invoice = services.convert(order, Kind.INVOICE)
    steps = [lambda: services.issue(invoice), lambda: services.fulfil(order)]
    for step in steps if first == "invoice" else reversed(steps):
        step()
        assert stock.on_hand(tea) == 90
    assert fresh(order).status == Status.FULFILLED and fresh(invoice).status == Status.ISSUED


def test_order_says_it_takes_stock_only_when_it_will(customer, tea):
    order = make(Kind.ORDER, customer, of(tea))
    assert services.actions(order)[0].label == "Mark fulfilled (takes stock out)"
    services.issue(services.convert(order, Kind.INVOICE))
    assert services.actions(fresh(order))[0].label == "Mark fulfilled"


def test_a_quote_becomes_an_order_or_an_invoice_not_both(customer, tea):
    quote = make(Kind.QUOTE, customer, of(tea))
    order = services.convert(quote, Kind.ORDER)
    with pytest.raises(services.OrderError):
        services.convert(quote, Kind.INVOICE)
    services.cancel(order)
    invoice = services.convert(quote, Kind.INVOICE)  # the order fell through
    services.issue(invoice)
    assert stock.on_hand(tea) == 90


def test_documents_made_twice_from_one_quote_before_still_take_stock_once(customer, tea):
    """0.5.0 allowed an order and an invoice from the same quote."""
    quote = make(Kind.QUOTE, customer, of(tea))
    invoice = make(Kind.INVOICE, customer, of(tea), source=quote)
    order = make(Kind.ORDER, customer, of(tea), source=quote)
    services.issue(invoice)
    services.fulfil(order)
    assert stock.on_hand(tea) == 90
    with pytest.raises(services.OrderError):
        services.convert(order, Kind.INVOICE)  # billed already


def test_part_invoiced_order_takes_the_rest_when_fulfilled(customer, tea):
    order = make(Kind.ORDER, customer, of(tea, 10))
    invoice = services.convert(order, Kind.INVOICE)
    services.update_document(invoice, lines=[of(tea, 4)], taxes=[])
    services.issue(invoice)
    assert stock.on_hand(tea) == 96
    services.fulfil(order)
    assert stock.on_hand(tea) == 90


def test_voiding_an_invoice_puts_back_only_goods_that_did_not_go(customer, tea):
    order = make(Kind.ORDER, customer, of(tea))
    invoice = services.convert(order, Kind.INVOICE)
    services.issue(invoice)
    services.void(invoice)
    assert stock.on_hand(tea) == 100  # the order is still open: nothing has gone
    again = services.convert(order, Kind.INVOICE)
    services.issue(again)
    services.fulfil(order)
    services.void(again)
    assert stock.on_hand(tea) == 90  # delivered: the goods are gone all the same
    services.issue(services.convert(fresh(order), Kind.INVOICE))
    assert stock.on_hand(tea) == 90


# --- billing a purchase order -------------------------------------------------


def test_each_delivery_can_be_billed(supplier, tea):
    order = make(Kind.PURCHASE_ORDER, supplier, of(tea, 10))
    services.mark_sent(order)
    line = str(order.lines.get().pk)
    for arrived in (4, 6):
        services.receive(order, {line: arrived})
        bill = services.convert(order, Kind.BILL)
        assert bill.lines.get().quantity == arrived
        with pytest.raises(services.OrderError):
            services.convert(order, Kind.BILL)  # this delivery is billed
        services.issue(bill)
    assert stock.on_hand(tea) == 110
    assert [step["state"] for step in services.lifecycle(fresh(order))][:3] == [
        "current",
        "done",
        "done",
    ]


def test_order_billed_before_delivery_is_not_billed_again(supplier, tea):
    order = make(Kind.PURCHASE_ORDER, supplier, of(tea, 10))
    services.mark_sent(order)
    bill = services.convert(order, Kind.BILL)
    assert bill.lines.get().quantity == 10
    assert not services.can_edit(fresh(order)) and not services.allowed(fresh(order), "cancel")
    services.receive(order, {str(order.lines.get().pk): 10})
    with pytest.raises(services.OrderError):
        services.convert(order, Kind.BILL)
    services.delete_document(bill)
    assert services.convert(order, Kind.BILL).lines.get().quantity == 10


def test_changing_a_bill_keeps_what_it_covers(supplier, tea):
    order = make(Kind.PURCHASE_ORDER, supplier, of(tea, 10))
    services.mark_sent(order)
    services.receive(order, {str(order.lines.get().pk): 10})
    bill = services.convert(order, Kind.BILL)
    services.update_document(bill, lines=[of(tea, 7)], taxes=[])  # the line was typed again
    assert services.convert(order, Kind.BILL).lines.get().quantity == 3


# --- tax per line -------------------------------------------------------------


def test_each_rate_applies_to_its_own_lines(customer, low, high):
    invoice = make(
        Kind.INVOICE,
        customer,
        {"description": "Tea", "unit_price": "100", "taxes": [low]},
        {"description": "Pot", "unit_price": "100", "taxes": [high]},
        {"description": "Deposit", "unit_price": "50", "taxes": []},
    )
    found = [(t.name, t.base, t.amount) for t in invoice.taxes.all()]
    assert found == [("Low", D("100"), D("5.00")), ("High", D("100"), D("18.00"))]
    assert (invoice.subtotal, invoice.tax_total, invoice.total) == (D("250"), D("23"), D("273"))
    assert [line.tax_label for line in invoice.lines.all()] == ["5%", "18%", ""]


def test_line_tax_comes_from_the_line_then_the_product_then_the_document(
    customer, tea, cups, low, high
):
    ProductTax.objects.create(product_id=tea.pk, tax_rate=low)
    ProductTax.objects.create(product_id=cups.pk, tax_rate=None)  # never taxed
    invoice = make(
        Kind.INVOICE,
        customer,
        of(tea, 1),
        of(cups, 1),
        {"description": "Delivery", "unit_price": "5"},
        of(tea, 1, taxes=[high]),
        taxes=[high],
    )
    assert [line.tax_label for line in invoice.lines.all()] == ["5%", "", "18%", "18%"]


def test_conversions_and_copies_keep_each_lines_tax(customer, low, high):
    quote = make(
        Kind.QUOTE,
        customer,
        {"description": "Tea", "unit_price": "100", "taxes": [low]},
        {"description": "Pot", "unit_price": "100", "taxes": [high]},
    )
    high.rate = D("20")
    high.save()
    invoice = services.convert(quote, Kind.INVOICE)
    assert invoice.tax_total == D("23.00")  # as quoted, not today's rate


def test_products_usual_tax_is_a_field_on_its_page(client, tea, low):
    signed_in(client, Role.OWNER)
    page = client.get(f"/inventory/products/{tea.pk}/edit/").content.decode()
    assert "Usual tax" in page
    form = {
        "sku": "TEA",
        "name": "Assam tea",
        "unit": "box",
        "sale_price": "10",
        "cost_price": "6",
        "reorder_level": "0",
        "min_order_qty": "0",
        "track_stock": "on",
        "is_active": "on",
        "orders_tax": str(low.pk),
    }
    client.post(f"/inventory/products/{tea.pk}/edit/", form)
    assert ProductTax.objects.get(product_id=tea.pk).tax_rate == low
    assert "Low (5%)" in client.get(f"/inventory/products/{tea.pk}/").content.decode()
    client.post(f"/inventory/products/{tea.pk}/edit/", {**form, "orders_tax": ""})
    assert not ProductTax.objects.exists()


def test_old_documents_get_their_taxes_on_their_lines(customer, supplier, tea, high):
    """Migration 0006, on rows as 0.5.0 left them."""
    invoice = make(Kind.INVOICE, customer, {"description": "Tea", "unit_price": "100"})
    DocumentLine.objects.filter(document=invoice).update(taxes=[])
    Document.objects.filter(pk=invoice.pk).update(tax_total=D("18"), total=D("118"))
    for position, name in enumerate(("CGST", "SGST")):
        DocumentTax.objects.create(
            document=invoice,
            tax_rate=high,
            name=name,
            rate=D("9"),
            amount=D("9"),
            position=position,
        )
    order = make(Kind.PURCHASE_ORDER, supplier, of(tea, 10))
    bill = services.convert(order, Kind.BILL)
    DocumentLine.objects.filter(document=bill).update(from_line=None)
    migration = import_module("modules.orders.migrations.0006_fill_line_taxes")
    migration.fill(apps, SimpleNamespace(connection=connection))
    tax = invoice.lines.get().taxes[0]
    assert (tax["name"], D(tax["rate"]), tax["tax_rate"]) == ("High", D("18"), str(high.pk))
    assert {t.base for t in invoice.taxes.all()} == {D("100")}
    assert bill.lines.get().from_line == order.lines.get().pk


# --- credit notes -------------------------------------------------------------


def issued_invoice(customer, *lines, **extra):
    invoice = make(Kind.INVOICE, customer, *lines, **extra)
    return services.issue(invoice)


def test_credit_note_for_a_paid_invoice_is_refunded_and_restocked(customer, tea, high):
    invoice = issued_invoice(customer, of(tea, 10), taxes=[high])
    services.record_payment(invoice, amount="118")
    note = services.convert(invoice, Kind.CREDIT_NOTE)
    assert (note.number, note.total, note.restock) == ("", D("118"), True)
    services.update_document(note, lines=[of(tea, 3)], taxes=[high], notes="Three were broken")
    note = services.issue(note)
    assert (note.number, note.total, note.balance) == ("CN-0001", D("35.40"), D("35.40"))
    assert stock.on_hand(tea) == 93
    assert stock.movements(product=tea).first().kind == "return"
    assert fresh(invoice).status_label == "Paid" and fresh(invoice).balance == 0
    with pytest.raises(services.OrderError, match="still to refund"):
        services.record_payment(note, amount="36")
    services.record_payment(note, amount="35.40")
    assert fresh(note).status_label == "Refunded"
    # What's left can still be credited, once.
    assert services.convert(fresh(invoice), Kind.CREDIT_NOTE).lines.get().quantity == 7


def test_credit_note_for_an_unpaid_invoice_lowers_what_is_owed(customer, tea):
    invoice = issued_invoice(customer, of(tea, 10))
    services.record_payment(invoice, amount="30")
    note = services.issue(services.convert(fresh(invoice), Kind.CREDIT_NOTE))
    # 100 invoiced, 30 paid: 70 comes off what's owed and 30 goes back.
    assert (note.amount_credited, note.balance) == (D("70"), D("30"))
    invoice = fresh(invoice)
    assert (invoice.amount_credited, invoice.balance) == (D("70"), D("0"))
    assert services.unpaid_summary()["count"] == 0
    assert list(services.documents(Kind.CREDIT_NOTE, status="unpaid")) == [note]
    assert not services.allowed(invoice, "void")
    services.void(note)
    assert fresh(invoice).balance == D("70") and stock.on_hand(tea) == 90


def test_credit_note_when_the_goods_did_not_come_back(customer, tea):
    invoice = issued_invoice(customer, of(tea, 10))
    note = services.convert(invoice, Kind.CREDIT_NOTE)
    services.update_document(note, lines=[of(tea, 10)], taxes=[], restock=False)
    services.issue(note)
    assert stock.on_hand(tea) == 90
    assert fresh(invoice).status_label == "Credited"
    services.void(note)
    assert stock.on_hand(tea) == 90


def test_credit_note_cannot_take_back_more_than_was_invoiced(customer, tea, cups):
    invoice = issued_invoice(customer, of(tea, 10))
    first, second = (services.convert(invoice, Kind.CREDIT_NOTE), None)
    with pytest.raises(services.OrderError):
        services.convert(invoice, Kind.CREDIT_NOTE)  # the draft has it all
    with pytest.raises(services.OrderError, match="Cups isn't on Invoice INV-0001"):
        services.update_document(first, lines=[of(cups, 1)], taxes=[])
    services.update_document(first, lines=[of(tea, 6)], taxes=[])
    second = services.convert(invoice, Kind.CREDIT_NOTE)
    services.update_document(second, lines=[of(tea, 5)], taxes=[])
    services.issue(first)
    with pytest.raises(services.OrderError, match="only 4 left to credit"):
        services.issue(second)
    services.update_document(second, lines=[of(tea, 4, unit_price="50")], taxes=[])
    with pytest.raises(services.OrderError, match="more than the 40.00 left"):
        services.issue(second)
    with pytest.raises(services.OrderError, match="made from an invoice"):
        make(Kind.CREDIT_NOTE, customer, of(tea, 1))


def test_credit_notes_come_off_sales_everywhere(customer, tea):
    invoice = issued_invoice(customer, of(tea, 10))
    services.record_payment(invoice, amount="100")
    note = services.convert(fresh(invoice), Kind.CREDIT_NOTE)
    services.update_document(note, lines=[of(tea, 4)], taxes=[])
    services.issue(note)
    services.record_payment(note, amount="40")
    today = timezone.localdate()
    numbers = services.dashboard()
    assert numbers["year_total"] == numbers["paid_this_month"] == D("60")
    assert numbers["top_customers"] == [{"contact_name": "Acme Traders", "total": D("60")}]
    report = services.report(Kind.INVOICE, today, today + timezone.timedelta(days=1))
    assert (report["count"], report["subtotal"], report["credited"]) == (1, D("60"), D("40"))
    assert (report["payments"], report["outstanding"]) == (D("60"), D("0"))
    assert report["by_product"][0]["quantity"] == 6


def test_credit_note_pages(client, customer, tea, high):
    invoice = issued_invoice(customer, of(tea, 10), taxes=[high])
    signed_in(client)
    assert client.get("/orders/credit-notes/new/")["Location"] == "/orders/invoices/"
    response = client.post(f"/orders/{invoice.pk}/make/credit-notes/")
    note = Document.objects.get(kind=Kind.CREDIT_NOTE)
    assert response["Location"] == f"/orders/{note.pk}/edit/"
    page = client.get(response["Location"]).content.decode()
    assert "the goods came back" in page.lower() and "TEA · Assam tea" in page
    line = note.lines.get()
    client.post(
        f"/orders/{note.pk}/edit/",
        {
            "issue_date": timezone.localdate().isoformat(),
            "reference": "",
            "notes": "Wrong tea",
            "taxes": [f"rate:{high.pk}"],
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "1",
            "lines-0-product": str(tea.pk),
            "lines-0-product_text": "TEA · Assam tea",
            "lines-0-from_line": str(line.from_line),
            "lines-0-quantity": "2",
            "lines-0-unit_price": "10",
            "save": "1",
        },
    )
    note = fresh(note)
    assert (note.total, note.notes, note.restock) == (D("23.60"), "Wrong tea", False)
    assert note.lines.get().from_line == line.from_line
    client.post(f"/orders/{note.pk}/do/issue/")
    for url in ("", "pdf/", "email/"):
        assert client.get(f"/orders/{note.pk}/{url}").status_code == 200
    page = client.get(f"/orders/{note.pk}/").content.decode()
    assert "CN-0001" in page and "Taken off INV-0001" in page
    assert "CN-0001" in client.get("/orders/credit-notes/").content.decode()
    assert "Credited" in client.get(f"/orders/{invoice.pk}/").content.decode()
    assert pdf.render(note).startswith(b"%PDF")


# --- cost of goods sold -------------------------------------------------------


def test_goods_cost_what_they_did_when_sold(customer, supplier, tea):
    today = timezone.localdate()
    month, tomorrow = today.replace(day=1), today + timezone.timedelta(days=1)
    invoice = issued_invoice(customer, of(tea, 10), {"description": "Delivery", "unit_price": "5"})
    services.issue(make(Kind.BILL, supplier, of(tea, 50, unit_price="6")))
    services.issue(make(Kind.BILL, supplier, {"description": "Electricity", "unit_price": "30"}))
    tea.cost_price = D("9")
    tea.save()
    totals = services.month_totals(month, tomorrow)
    assert totals == {"invoice": {month: D("105")}, "goods": {month: D("60")}, "bill": {month: 30}}
    note = services.convert(invoice, Kind.CREDIT_NOTE)
    services.update_document(note, lines=[of(tea, 5)], taxes=[], restock=True)
    services.issue(note)
    totals = services.month_totals(month, tomorrow)
    assert totals["invoice"][month] == D("55") and totals["goods"][month] == D("30")


def test_goods_sold_before_costs_were_kept_use_the_cost_price_now(customer, tea):
    today = timezone.localdate()
    issued_invoice(customer, of(tea, 10))
    _relax_database_rules("on")  # Postgres keeps an issued invoice's lines as they are
    DocumentLine.objects.update(unit_cost=None)
    _relax_database_rules("off")
    totals = services.month_totals(today, today + timezone.timedelta(days=1))
    assert list(totals["goods"].values()) == [D("60")]


# --- the editor ---------------------------------------------------------------


def editor(contact, *lines, **extra):
    data = {
        "contact": contact.pk,
        "issue_date": timezone.localdate().isoformat(),
        "lines-TOTAL_FORMS": str(len(lines)),
        "lines-INITIAL_FORMS": "0",
        **extra,
    }
    for i, values in enumerate(lines):
        data.update({f"lines-{i}-{key}": value for key, value in values.items()})
    return data


def test_product_search(client, tea, cups):
    signed_in(client)
    found = client.get("/orders/products/", {"kind": "invoices", "q": "as"}).json()["products"]
    assert found == [
        {
            "id": str(tea.pk),
            "label": "TEA · Assam tea",
            "name": "Assam tea",
            "price": "10.00",
            "unit": "box",
            "on_hand": "100",
        }
    ]
    bills = client.get("/orders/products/", {"kind": "bills", "q": "cup"}).json()["products"]
    assert bills[0]["price"] == "12.00"
    signed_in(client, Role.STAFF)
    assert client.get("/orders/products/", {"kind": "invoices"}).status_code == 403


def test_a_typed_sku_is_enough_without_javascript(client, customer, tea):
    signed_in(client)
    typed = {"product": "", "product_text": "tea", "quantity": "2"}
    client.post("/orders/invoices/new/", editor(customer, typed, save="1"))
    assert Document.objects.get().lines.get().product_id == tea.pk
    wrong = {"product": str(tea.pk), "product_text": "Teapot", "quantity": "2"}
    page = client.post("/orders/invoices/new/", editor(customer, wrong, save="1"))
    assert b"No product matches" in page.content and Document.objects.count() == 1


def test_live_totals_use_the_lines_that_make_sense_so_far(client, customer, tea, low, high):
    signed_in(client)
    data = editor(
        customer,
        {"product": str(tea.pk), "product_text": "TEA · Assam tea", "tax": f"rate:{low.pk}"},
        {"description": "Pot", "unit_price": "100"},
        {"description": "Half typed", "unit_price": "1x"},
        taxes=[f"rate:{high.pk}"],
    )
    page = client.post("/orders/invoices/preview/", data).content.decode()
    assert "€110.00" in page and "€0.50" in page and "€18.00" in page and "€128.50" in page
    assert not Document.objects.exists()
    assert client.post("/orders/invoices/preview/", editor(customer)).content.strip() == b""


def test_editing_shows_a_lines_own_tax_only_when_it_differs(client, customer, low, high):
    invoice = make(
        Kind.INVOICE,
        customer,
        {"description": "Tea", "unit_price": "100", "taxes": [low]},
        {"description": "Pot", "unit_price": "100"},
        {"description": "Lid", "unit_price": "100"},
        taxes=[high],
    )
    signed_in(client)
    formset = client.get(f"/orders/{invoice.pk}/edit/").context["formset"]
    assert [form.initial.get("tax") for form in formset.forms][:3] == [f"rate:{low.pk}", "", ""]


def test_the_default_tax_is_ticked_on_a_new_document_and_only_then(client, customer):
    normal = TaxRate.objects.create(name="Normal", rate=D("20"), is_default=True)
    other = TaxRate.objects.create(name="Other", rate=D("7"))
    signed_in(client)

    def ticked(url):
        form = client.get(url).context["form"]
        return form["taxes"].value()

    assert ticked("/orders/invoices/new/") == [f"rate:{normal.pk}"]
    line = {"description": "Tasting", "quantity": D(1), "unit_price": D(50)}
    untaxed = services.create_document(Kind.INVOICE, contact=customer, lines=[line], taxes=[])
    assert ticked(f"/orders/{untaxed.pk}/edit/") == []
    reduced = services.create_document(Kind.INVOICE, contact=customer, lines=[line], taxes=[other])
    assert ticked(f"/orders/{reduced.pk}/edit/") == [f"rate:{other.pk}"]


def test_a_rate_is_not_said_twice(low):
    assert str(TaxRate(name="GST 18%", rate=D("18"))) == "GST 18%"
    assert str(TaxRate(name="VAT", rate=D("5.50"))) == "VAT (5.5%)"
    assert str(TaxRate(name="Was 5%", rate=D("6"))) == "Was 5% (6%)"


def test_credit_alone_is_not_called_a_payment(client, customer, tea):
    invoice = issued_invoice(customer, of(tea, 10))
    note = services.convert(invoice, Kind.CREDIT_NOTE)
    services.issue(
        services.update_document(note, lines=[of(tea, 4)], taxes=[], issue_date=note.issue_date)
    )
    signed_in(client)
    page = client.get(f"/orders/{invoice.pk}/").content.decode()
    assert "Part credited" in page and "Partly paid" not in page
    services.record_payment(fresh(invoice), amount=D(10))
    page = client.get(f"/orders/{invoice.pk}/").content.decode()
    assert "Partly paid" in page and "Part credited" not in page


def test_an_invoice_credited_in_full_is_not_called_paid(customer, tea):
    invoice = issued_invoice(customer, of(tea, 10))
    services.issue(services.convert(invoice, Kind.CREDIT_NOTE))
    invoice = fresh(invoice)
    assert invoice.status_label == "Credited"
    labels = [step["label"] for step in services.lifecycle(invoice)]
    assert "Credited" in labels and "Paid" not in labels
