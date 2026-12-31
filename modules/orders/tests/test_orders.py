from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from contacts import services as contacts
from core.models import BusinessProfile, User
from core.modules import disable, enable
from core.roles import Role, assign_role
from modules.inventory import services as stock
from modules.inventory.models import Product
from modules.orders import services
from modules.orders.models import Document, Kind, NumberSequence, Payment, Status, TaxRate

pytestmark = pytest.mark.django_db
D = Decimal


@pytest.fixture(autouse=True)
def modules_on():
    enable("contacts")
    enable("orders")
    enable("inventory")
    profile = BusinessProfile.get()
    profile.name, profile.currency = "Asha Tea House", "EUR"
    profile.save()


@pytest.fixture
def customer():
    return contacts.create_contact(
        kind="company", name="Acme Traders", is_customer=True, city="Pune", country="IN"
    )


@pytest.fixture
def supplier():
    return contacts.create_contact(kind="company", name="Leaf Co", is_vendor=True)


@pytest.fixture
def tea():
    return Product.objects.create(
        sku="TEA", name="Assam tea", unit="box", sale_price=D("10.00"), cost_price=D("6.00")
    )


@pytest.fixture
def vat():
    return TaxRate.objects.create(name="VAT", rate=D("20"), is_default=True)


def line(description="Consulting", quantity=1, unit_price="100", **extra):
    return {"description": description, "quantity": quantity, "unit_price": unit_price, **extra}


def signed_in(client, role):
    user = User.objects.create_user(f"user-{role.name.lower()}")
    assign_role(user, role)
    client.force_login(user)
    return user


# --- numbering and totals ---------------------------------------------------


def test_numbers_are_sequential_per_kind(customer):
    first = services.create_document(Kind.INVOICE, contact=customer, lines=[line()])
    second = services.create_document(Kind.INVOICE, contact=customer, lines=[line()])
    quote = services.create_document(Kind.QUOTE, contact=customer, lines=[line()])
    first, second = services.issue(first), services.issue(second)
    assert (first.number, second.number, quote.number) == ("INV-0001", "INV-0002", "Q-0001")


def test_invoices_get_their_number_when_issued_so_deleting_a_draft_leaves_no_gap(customer, tea):
    kept, dropped, last = (
        services.create_document(Kind.INVOICE, contact=customer, lines=[line()]) for _ in range(3)
    )
    assert kept.number == "" and str(kept) == "Draft invoice"
    services.issue(kept)
    services.delete_document(dropped)
    assert services.issue(last).number == "INV-0002"
    short = services.create_document(
        Kind.INVOICE, contact=customer, lines=[{"product_id": tea.pk, "quantity": 1}]
    )
    with pytest.raises(services.OrderError, match="Not enough stock"):
        services.issue(short)  # refused: takes no number either
    stock.receive(tea, 1)
    assert services.issue(short).number == "INV-0003"


def test_numbering_skips_numbers_in_use(customer):
    services.issue(services.create_document(Kind.INVOICE, contact=customer, lines=[line()]))
    seq = NumberSequence.objects.get(kind=Kind.INVOICE)
    seq.prefix, seq.next_number, seq.padding = "INV-", 1, 4
    seq.save()
    assert services.next_number(Kind.INVOICE) == "INV-0002"


def test_totals_with_discount_and_taxes(customer, vat):
    gst = TaxRate.objects.create(name="Extra", rate=D("2.5"))
    document = services.create_document(
        Kind.INVOICE,
        contact=customer,
        lines=[line(quantity=3, unit_price="9.99", discount_percent="10"), line(unit_price="0.01")],
        taxes=[vat, gst],
    )
    assert document.subtotal == D("26.98")  # 26.973 → 26.97, + 0.01
    assert [t.amount for t in document.taxes.all()] == [D("5.40"), D("0.67")]
    assert document.total == D("33.05")
    assert document.currency == "EUR"
    assert document.contact_address == "Pune\nIN"


def test_default_taxes_apply_when_none_given(customer, vat):
    document = services.create_document(Kind.QUOTE, contact=customer, lines=[line()])
    assert [t.name for t in document.taxes.all()] == ["VAT"]
    assert document.total == D("120.00")


def test_tax_snapshot_survives_rate_change(customer, vat):
    document = services.create_document(Kind.INVOICE, contact=customer, lines=[line()])
    vat.rate = D("25")
    vat.save()
    vat.delete()
    document.refresh_from_db()
    assert document.taxes.get().rate == D("20")
    assert document.total == D("120.00")


def test_document_needs_lines_and_descriptions(customer):
    with pytest.raises(services.OrderError, match="at least one line"):
        services.create_document(Kind.INVOICE, contact=customer, lines=[])
    with pytest.raises(services.OrderError, match="description"):
        services.create_document(Kind.INVOICE, contact=customer, lines=[line(description="")])


def test_line_quantity_defaults_to_one_and_is_checked(customer):
    document = services.create_document(
        Kind.INVOICE, contact=customer, lines=[{"description": "Freight", "unit_price": "35"}]
    )
    assert document.lines.get().quantity == 1 and document.total == D("35.00")
    with pytest.raises(services.OrderError, match="Line 1: Ensure this value is greater"):
        services.create_document(Kind.INVOICE, contact=customer, lines=[line(quantity="-2")])


def test_product_fills_line(customer, supplier, tea):
    sale = services.create_document(
        Kind.INVOICE,
        contact=customer,
        lines=[{"product_id": tea.pk, "quantity": 2, "unit_price": None}],
    )
    purchase = services.create_document(
        Kind.PURCHASE_ORDER,
        contact=supplier,
        lines=[{"product_id": tea.pk, "quantity": 2, "unit_price": None}],
    )
    sale_line, purchase_line = sale.lines.get(), purchase.lines.get()
    assert (sale_line.sku, sale_line.description, sale_line.unit) == ("TEA", "Assam tea", "box")
    assert (sale_line.unit_price, purchase_line.unit_price) == (D("10.00"), D("6.00"))


# --- sales flow and stock ---------------------------------------------------


def test_quote_to_order_to_invoice(customer, tea, vat):
    stock.receive(tea, 5)
    quote = services.create_document(
        Kind.QUOTE,
        contact=customer,
        lines=[{"product_id": tea.pk, "quantity": 3}],
        reference="PO 77",
    )
    services.mark_sent(quote)
    order = services.convert(quote, Kind.ORDER)
    quote.refresh_from_db()
    assert quote.status == Status.ACCEPTED
    assert (order.number, order.status, order.source, order.reference) == (
        "SO-0001",
        Status.OPEN,
        quote,
        "PO 77",
    )
    assert order.total == quote.total == D("36.00")
    with pytest.raises(services.OrderError):
        services.convert(quote, Kind.ORDER)  # already made

    services.fulfil(order)
    assert stock.on_hand(tea) == 2
    invoice = services.convert(order, Kind.INVOICE)
    services.issue(invoice)
    assert stock.on_hand(tea) == 2  # the order already took the stock
    invoice.refresh_from_db()
    assert invoice.status == Status.ISSUED and not invoice.stock_applied
    assert invoice.due_date == invoice.issue_date


def test_invoice_takes_stock_and_refuses_shortage(customer, tea):
    stock.receive(tea, 1)
    invoice = services.create_document(
        Kind.INVOICE, contact=customer, lines=[{"product_id": tea.pk, "quantity": 2}]
    )
    with pytest.raises(services.OrderError, match="Not enough stock: TEA"):
        services.issue(invoice)
    invoice.refresh_from_db()
    assert invoice.status == Status.DRAFT
    stock.receive(tea, 1)
    services.issue(invoice)
    assert stock.on_hand(tea) == 0
    movement = stock.movements(product=tea).first()
    assert (movement.reference, movement.source_id) == ("INV-0001", str(invoice.pk))


def test_void_puts_stock_back(customer, tea):
    stock.receive(tea, 3)
    invoice = services.create_document(
        Kind.INVOICE, contact=customer, lines=[{"product_id": tea.pk, "quantity": 2}]
    )
    services.issue(invoice)
    services.void(invoice)
    assert stock.on_hand(tea) == 3
    assert stock.movements(product=tea).first().kind == "return"


def test_without_inventory_no_stock_moves(customer, tea):
    disable("inventory")
    invoice = services.create_document(
        Kind.INVOICE,
        contact=customer,
        lines=[{"product_id": tea.pk, "quantity": 5, "description": "Tea", "unit_price": "1"}],
    )
    services.issue(invoice)
    assert stock.on_hand(tea) == 0
    assert not services.has_products() and services.search_products("tea", Kind.INVOICE) == []


def test_order_cancel_only_before_fulfilment(customer):
    order = services.create_document(Kind.ORDER, contact=customer, lines=[line()])
    services.fulfil(order)
    with pytest.raises(services.OrderError):
        services.cancel(order)
    other = services.create_document(Kind.ORDER, contact=customer, lines=[line()])
    assert services.cancel(other).status == Status.CANCELLED


def test_editing_is_locked_after_issue(customer):
    invoice = services.create_document(Kind.INVOICE, contact=customer, lines=[line()])
    services.update_document(invoice, lines=[line(unit_price="50")], taxes=[])
    invoice.refresh_from_db()
    assert invoice.total == D("50.00")
    services.issue(invoice)
    with pytest.raises(services.OrderError, match="can't be changed"):
        services.update_document(invoice, lines=[line()], taxes=[])


# --- purchases --------------------------------------------------------------


def test_purchase_order_partial_receipts_and_bill(supplier, tea, vat):
    store = stock.active_locations().first()
    po = services.create_document(
        Kind.PURCHASE_ORDER,
        contact=supplier,
        lines=[{"product_id": tea.pk, "quantity": 10}, line("Shipping", unit_price="15")],
    )
    services.mark_sent(po)
    tea_line, ship_line = po.lines.all()
    services.receive(po, {str(tea_line.pk): 4}, location=store)
    po.refresh_from_db()
    assert po.status == Status.PARTIAL and stock.on_hand(tea) == 4
    with pytest.raises(services.OrderError, match="only 6 still to come"):
        services.receive(po, {str(tea_line.pk): 7})
    with pytest.raises(services.OrderError, match="cancel|now"):
        services.cancel(po)  # something arrived

    bill = services.convert(po, Kind.BILL)  # bills what arrived
    assert [(ln.description, ln.quantity) for ln in bill.lines.all()] == [("Assam tea", 4)]
    services.issue(bill)
    assert stock.on_hand(tea) == 4  # a bill from a PO doesn't receive again

    services.receive(po, {str(tea_line.pk): 6, str(ship_line.pk): 1})
    po.refresh_from_db()
    assert po.status == Status.RECEIVED and stock.on_hand(tea) == 10


def test_standalone_bill_receives_stock(supplier, tea):
    bill = services.create_document(
        Kind.BILL, contact=supplier, lines=[{"product_id": tea.pk, "quantity": 2}]
    )
    services.issue(bill)
    assert stock.on_hand(tea) == 2
    bill.refresh_from_db()
    assert bill.status_label == "Recorded"


# --- payments ---------------------------------------------------------------


def test_payments_and_balance(customer):
    invoice = services.create_document(Kind.INVOICE, contact=customer, lines=[line()], taxes=[])
    with pytest.raises(services.OrderError):
        services.record_payment(invoice, amount=10)  # still a draft
    services.issue(invoice)
    services.record_payment(invoice, amount="40", method=Payment.Method.CASH)
    invoice.refresh_from_db()
    assert (invoice.amount_paid, invoice.balance, invoice.payment_state) == (
        D("40.00"),
        D("60.00"),
        "partly paid",
    )
    with pytest.raises(services.OrderError, match="more than the 60.00"):
        services.record_payment(invoice, amount="61")
    with pytest.raises(services.OrderError):
        services.void(invoice)  # has a payment
    last = services.record_payment(invoice, amount="60")
    invoice.refresh_from_db()
    assert invoice.status_label == "Paid"
    services.delete_payment(last)
    invoice.refresh_from_db()
    assert invoice.balance == D("60.00")


def test_unpaid_and_overdue(customer):
    invoice = services.create_document(
        Kind.INVOICE,
        contact=customer,
        lines=[line()],
        taxes=[],
        issue_date=timezone.localdate() - timedelta(days=40),
        due_date=timezone.localdate() - timedelta(days=10),
    )
    services.issue(invoice)
    summary = services.unpaid_summary()
    assert summary == {"count": 1, "owed": D("100.00"), "overdue": 1}
    assert list(services.documents(Kind.INVOICE, status="overdue")) == [invoice]


def test_delete_rules(customer):
    draft = services.create_document(Kind.INVOICE, contact=customer, lines=[line()])
    services.delete_document(draft)
    issued = services.create_document(Kind.INVOICE, contact=customer, lines=[line()])
    services.issue(issued)
    with pytest.raises(services.OrderError, match="void"):
        services.delete_document(issued)


def test_contact_on_a_document_cannot_be_deleted(client, customer):
    services.create_document(Kind.QUOTE, contact=customer, lines=[line()])
    signed_in(client, Role.OWNER)
    response = client.post(f"/contacts/{customer.pk}/delete/", follow=True)
    assert b"used elsewhere" in response.content
    assert contacts.get_contact(customer.pk) is not None


def test_create_quote_for_other_modules(customer):
    quote = services.create_quote(customer.pk, [line("Tea tasting", unit_price="250")])
    summary = services.summary(quote.pk)
    assert (summary["label"], summary["status"], summary["total"]) == (
        "Quote Q-0001",
        "Draft",
        D("250.00"),
    )
    with pytest.raises(services.OrderError):
        services.create_quote("00000000-0000-0000-0000-000000000000", [line()])


# --- pages ------------------------------------------------------------------


def _form(contact, *lines, **extra):
    data = {
        "contact": contact.pk,
        "issue_date": timezone.localdate().isoformat(),
        "due_date": "",
        "reference": "",
        "terms": "",
        "notes": "",
        "lines-TOTAL_FORMS": str(len(lines)),
        "lines-INITIAL_FORMS": "0",
        "lines-MIN_NUM_FORMS": "0",
        "lines-MAX_NUM_FORMS": "1000",
        **extra,
    }
    for i, values in enumerate(lines):
        for key, value in values.items():
            data[f"lines-{i}-{key}"] = value
    return data


def test_create_invoice_page(client, customer, tea, vat):
    signed_in(client, Role.MANAGER)
    data = _form(
        customer,
        {"product": str(tea.pk), "quantity": "2"},
        {"description": "Delivery", "quantity": "1", "unit_price": "5"},
        {},  # an empty line is ignored
        taxes=[f"rate:{vat.pk}"],
        save="1",
    )
    response = client.post("/orders/invoices/new/", data)
    invoice = Document.objects.get(kind=Kind.INVOICE)
    assert response["Location"] == invoice.get_absolute_url()
    assert invoice.total == D("30.00")
    page = client.get(invoice.get_absolute_url())
    assert b"Assam tea" in page.content and "€30.00".encode() in page.content


def test_recalculate_and_add_lines_do_not_save(client, customer, tea):
    signed_in(client, Role.MANAGER)
    data = _form(customer, {"product": str(tea.pk), "quantity": "3"}, recalculate="1")
    response = client.post("/orders/quotes/new/", data)
    assert response.context["preview"][0] == D("30.00")
    assert b'value="10.00"' in response.content  # price filled in
    data = _form(customer, {"description": "x"}, add_lines="1")
    response = client.post("/orders/quotes/new/", data)
    assert len(response.context["formset"].forms) == 4
    assert not Document.objects.exists()


def test_form_requires_a_line(client, customer):
    signed_in(client, Role.MANAGER)
    response = client.post("/orders/invoices/new/", _form(customer, {}, save="1"))
    assert b"Add at least one line" in response.content


def test_staff_can_view_not_change(client, customer):
    invoice = services.create_document(Kind.INVOICE, contact=customer, lines=[line()])
    signed_in(client, Role.STAFF)
    assert client.get("/orders/invoices/").status_code == 200
    assert client.get(invoice.get_absolute_url()).status_code == 200
    assert client.get("/orders/invoices/new/").status_code == 403
    assert client.post(f"/orders/{invoice.pk}/do/issue/").status_code == 403
    assert client.get("/orders/settings/taxes/").status_code == 403


def test_actions_and_payment_pages(client, customer):
    invoice = services.create_document(Kind.INVOICE, contact=customer, lines=[line()], taxes=[])
    signed_in(client, Role.MANAGER)
    client.post(f"/orders/{invoice.pk}/do/issue/")
    invoice.refresh_from_db()
    assert invoice.status == Status.ISSUED
    client.post(
        f"/orders/{invoice.pk}/payments/new/",
        {"date": "2026-11-26", "amount": "100", "method": "cash"},
    )
    invoice.refresh_from_db()
    assert invoice.status_label == "Paid"
    assert client.post(f"/orders/{invoice.pk}/do/nonsense/").status_code == 404


def test_convert_page(client, customer):
    quote = services.create_document(Kind.QUOTE, contact=customer, lines=[line()])
    signed_in(client, Role.MANAGER)
    response = client.post(f"/orders/{quote.pk}/make/invoices/")
    invoice = Document.objects.get(kind=Kind.INVOICE)
    assert response["Location"] == invoice.get_absolute_url()


def test_receive_page(client, supplier, tea):
    po = services.create_document(
        Kind.PURCHASE_ORDER, contact=supplier, lines=[{"product_id": tea.pk, "quantity": 5}]
    )
    services.mark_sent(po)
    signed_in(client, Role.MANAGER)
    po_line = po.lines.get()
    client.post(f"/orders/{po.pk}/receive/", {f"line-{po_line.pk}": "5"})
    assert stock.on_hand(tea) == 5


def test_settings_pages(client):
    signed_in(client, Role.OWNER)
    client.post(
        "/orders/settings/taxes/new/",
        {"name": "VAT", "rate": "20", "is_active": "on", "sort_order": "0"},
    )
    assert TaxRate.objects.get().rate == D("20")
    response = client.get("/orders/settings/numbering/")
    assert len(response.context["formset"].forms) == len(Kind)
    data = {"seq-TOTAL_FORMS": str(len(Kind)), "seq-INITIAL_FORMS": str(len(Kind))}
    for i, f in enumerate(response.context["formset"].forms):
        data[f"seq-{i}-id"] = f.instance.pk
        data[f"seq-{i}-prefix"] = "F-" if f.instance.kind == "invoice" else f.instance.prefix
        data[f"seq-{i}-next_number"] = "100" if f.instance.kind == "invoice" else "1"
        data[f"seq-{i}-padding"] = "4"
    client.post("/orders/settings/numbering/", data)
    assert services.next_number(Kind.INVOICE) == "F-0100"


def test_export_csv(client, customer):
    issued = services.create_document(Kind.INVOICE, contact=customer, lines=[line()], taxes=[])
    services.issue(issued)
    services.create_document(Kind.INVOICE, contact=customer, lines=[line()], taxes=[])
    signed_in(client, Role.STAFF)
    text = client.get("/orders/invoices/export/").content.decode("utf-8-sig")
    assert "INV-0001,Issued" in text and ",Draft" in text and "Acme Traders" in text


def test_dashboard_widget(client, customer):
    invoice = services.create_document(Kind.INVOICE, contact=customer, lines=[line()], taxes=[])
    services.issue(invoice)
    signed_in(client, Role.STAFF)
    content = client.get("/dashboard/panels/").content
    assert '<span class="stat-value">€100</span>'.encode() in content  # owed to you
    assert b"1 unpaid invoice<" in content


def test_pdf(client, customer, vat):
    profile = BusinessProfile.get()
    profile.address_line1, profile.city = "12 Market St", "Pune"
    profile.save()
    invoice = services.create_document(
        Kind.INVOICE,
        contact=customer,
        terms="Pay within 30 days <b>please</b>",
        lines=[
            line("Tea & biscuits <script>", quantity="1.5", unit_price="9.99", discount_percent="5")
        ],
    )
    assert invoice.file_name == "draft-invoice.pdf"
    services.issue(invoice)
    signed_in(client, Role.STAFF)
    response = client.get(f"/orders/{invoice.pk}/pdf/")
    assert response["Content-Type"] == "application/pdf"
    assert response["Content-Disposition"] == 'inline; filename="INV-0001.pdf"'
    assert response.content.startswith(b"%PDF")
    download = client.get(f"/orders/{invoice.pk}/pdf/", {"download": "1"})
    assert download["Content-Disposition"].startswith("attachment")


def states(document):
    return [(step["label"], step["state"]) for step in services.lifecycle(document)]


def test_lifecycle_of_a_sale(customer):
    quote = services.create_document(Kind.QUOTE, contact=customer, lines=[line()], taxes=[])
    assert states(quote) == [
        ("Quote", "current"),
        ("Sales order", "todo"),
        ("Invoice", "todo"),
        ("Paid", "todo"),
    ]
    services.mark_sent(quote)
    order = services.convert(quote, Kind.ORDER)
    invoice = services.convert(order, Kind.INVOICE)
    services.issue(invoice)
    services.record_payment(invoice, amount=D("40"))
    invoice.refresh_from_db()
    assert states(invoice) == [
        ("Quote", "done"),
        ("Sales order", "done"),
        ("Invoice", "current"),
        ("Partly paid", "current"),
    ]
    services.record_payment(invoice, amount=D("60"))
    quote.refresh_from_db()
    assert states(quote)[0] == ("Quote", "current") and states(quote)[-1] == ("Paid", "done")


def test_lifecycle_of_an_invoice_made_directly(customer):
    invoice = services.create_document(Kind.INVOICE, contact=customer, lines=[line()], taxes=[])
    assert states(invoice)[:3] == [
        ("Quote", "skipped"),
        ("Sales order", "skipped"),
        ("Invoice", "current"),
    ]


def test_lifecycle_of_a_purchase(supplier, tea):
    po = services.create_document(
        Kind.PURCHASE_ORDER, contact=supplier, lines=[{"product_id": tea.pk, "quantity": 2}]
    )
    assert states(po)[1] == ("Goods received", "todo")
    services.mark_sent(po)
    services.receive(po, {str(po.lines.get().pk): 2})
    po.refresh_from_db()
    assert states(po) == [
        ("Purchase order", "current"),
        ("Goods received", "done"),
        ("Bill", "todo"),
        ("Paid", "todo"),
    ]


def test_dashboard_numbers(customer):
    today = timezone.localdate()
    paid = services.create_document(Kind.INVOICE, contact=customer, lines=[line()], taxes=[])
    services.issue(paid)
    services.record_payment(paid, amount=D("100"))
    owed = services.create_document(
        Kind.INVOICE,
        contact=customer,
        lines=[line(unit_price="50")],
        taxes=[],
        due_date=today - timedelta(days=1),
    )
    services.issue(owed)
    services.create_document(Kind.QUOTE, contact=customer, lines=[line()], taxes=[])
    numbers = services.dashboard()
    assert numbers["quotes"] == 1
    assert numbers["invoices_unpaid"] == 1 and numbers["overdue"] == 1
    assert numbers["owed"] == D("50.00")
    assert numbers["paid_this_month"] == D("100.00")
    assert numbers["year_total"] == D("150.00")
    assert numbers["by_month"][-1]["total"] == D("150.00") and len(numbers["by_month"]) == 6
    assert numbers["top_customers"] == [{"contact_name": "Acme Traders", "total": D("150.00")}]


def test_document_page_shows_its_flow(client, customer):
    quote = services.create_document(Kind.QUOTE, contact=customer, lines=[line()], taxes=[])
    signed_in(client, Role.STAFF)
    content = client.get(quote.get_absolute_url()).content.decode()
    assert 'class="flow-step is-current" aria-current="step"' in content
    assert "Sales order" in content and "Not yet" in content
