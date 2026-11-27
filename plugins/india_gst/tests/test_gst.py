from decimal import Decimal as D

import pytest
from django.core.exceptions import ValidationError

from contacts import services as contacts
from core.models import BusinessProfile, User
from core.modules import enable
from core.roles import Role, assign_role
from modules.inventory.models import Product
from modules.orders import pdf, services
from modules.orders.models import Kind, TaxRate
from plugins.india_gst import gstin, words
from plugins.india_gst.models import ContactGst, GstBusiness, ProductGst

pytestmark = pytest.mark.django_db

PUNE = "27AAPFU0939F1ZV"  # a valid GSTIN in Maharashtra (27)


@pytest.fixture(autouse=True)
def gst_on():
    for key in ("contacts", "orders", "inventory", "india_gst"):
        enable(key)
    profile = BusinessProfile.get()
    profile.name, profile.currency = "Asha Traders", "INR"
    profile.save()
    business = GstBusiness.get()
    business.gstin, business.state = PUNE, "27"
    business.save()


@pytest.fixture
def gst18():
    return TaxRate.objects.create(name="GST 18%", rate=D("18"))


def customer(name="Mumbai Mart", state="27", gst=""):
    contact = contacts.create_contact(kind="company", name=name, is_customer=True)
    ContactGst.objects.create(contact_id=contact.pk, state=state, gstin=gst)
    return contact


def taxes(document):
    return [(t.name, t.rate, t.amount) for t in document.taxes.all()]


def line(price="1000"):
    return [{"description": "Tea", "quantity": 1, "unit_price": price}]


# --- GSTIN and words -----------------------------------------------------------


def test_gstin_check_character():
    gstin.validate(PUNE)
    gstin.validate(" 27aapfu0939f1zv ")  # spaces and case are forgiven
    with pytest.raises(ValidationError, match="last character"):
        gstin.validate("27AAPFU0939F1ZA")
    with pytest.raises(ValidationError, match="15 characters"):
        gstin.validate("27AAPFU0939")
    with pytest.raises(ValidationError, match="state code"):
        gstin.validate("99AAPFU0939F1Z" + gstin.check_character("99AAPFU0939F1Z"))
    assert gstin.state_of(PUNE) == "27"


@pytest.mark.parametrize(
    ("amount", "text"),
    [
        ("0", "Rupees Zero Only"),
        ("21", "Rupees Twenty-One Only"),
        ("128036.80", "Rupees One Lakh Twenty-Eight Thousand Thirty-Six and Eighty Paise Only"),
        ("10000000", "Rupees One Crore Only"),
        ("2500000.05", "Rupees Twenty-Five Lakh and Five Paise Only"),
        ("1999", "Rupees One Thousand Nine Hundred Ninety-Nine Only"),
    ],
)
def test_amount_in_words(amount, text):
    assert words.rupees(D(amount)) == text


# --- tax split ------------------------------------------------------------------


def test_same_state_splits_into_cgst_and_sgst(gst18):
    invoice = services.create_document(
        Kind.INVOICE, contact=customer(), lines=line(), taxes=[gst18]
    )
    assert taxes(invoice) == [("CGST", D("9"), D("90.00")), ("SGST", D("9"), D("90.00"))]
    assert invoice.total == D("1180.00")


def test_another_state_pays_igst(gst18):
    delhi = customer("Delhi Depot", state="07")
    invoice = services.create_document(Kind.INVOICE, contact=delhi, lines=line(), taxes=[gst18])
    assert taxes(invoice) == [("IGST", D("18"), D("180.00"))]


def test_union_territory_pays_utgst(gst18):
    GstBusiness.objects.update(state="04")
    chandigarh = customer("Sector 17 Stores", state="04")
    invoice = services.create_document(
        Kind.INVOICE, contact=chandigarh, lines=line(), taxes=[gst18]
    )
    assert [t[0] for t in taxes(invoice)] == ["CGST", "UTGST"]


def test_unknown_customer_state_is_taken_as_ours(gst18):
    walk_in = contacts.create_contact(name="Walk-in")
    invoice = services.create_document(Kind.INVOICE, contact=walk_in, lines=line(), taxes=[gst18])
    assert [t[0] for t in taxes(invoice)] == ["CGST", "SGST"]


def test_other_taxes_are_left_alone(gst18):
    cess = TaxRate.objects.create(name="Cess", rate=D("1"))
    invoice = services.create_document(
        Kind.INVOICE, contact=customer(), lines=line(), taxes=[gst18, cess]
    )
    assert [t[0] for t in taxes(invoice)] == ["CGST", "SGST", "Cess"]


def test_conversion_and_new_customer_work_it_out_again(gst18):
    quote = services.create_document(Kind.QUOTE, contact=customer(), lines=line(), taxes=[gst18])
    services.mark_sent(quote)
    order = services.convert(quote, Kind.ORDER)
    assert [t[0] for t in taxes(order)] == ["CGST", "SGST"]  # not split twice
    delhi = customer("Delhi Depot", state="07")
    services.update_document(order, lines=line(), taxes=list(order.taxes.all()), contact=delhi)
    assert taxes(order) == [("IGST", D("18"), D("180.00"))]


def test_switched_off_plugin_leaves_gst_as_it_is(gst18):
    from core.modules import disable

    disable("india_gst")
    invoice = services.create_document(
        Kind.INVOICE, contact=customer(), lines=line(), taxes=[gst18]
    )
    assert [t[0] for t in taxes(invoice)] == ["GST 18%"]


# --- forms, pages and the PDF ----------------------------------------------------


def owner(client):
    user = User.objects.create_user("asha")
    assign_role(user, Role.OWNER)
    client.force_login(user)


def test_contact_form_saves_gstin_and_state(client):
    owner(client)
    response = client.post(
        "/contacts/new/",
        {"kind": "company", "name": "Mumbai Mart", "is_customer": "on", "gst_gstin": PUNE.lower()},
    )
    assert response.status_code == 302
    contact = contacts.search_contacts("Mumbai").get()
    saved = ContactGst.objects.get(contact_id=contact.pk)
    assert (saved.gstin, saved.state) == (PUNE, "27")  # state taken from the GSTIN
    page = client.get(contact.get_absolute_url()).content.decode()
    assert PUNE in page and "27-Maharashtra" in page
    bad = client.post("/contacts/new/", {"kind": "company", "name": "X", "gst_gstin": "123"})
    assert bad.status_code == 200 and b"15 characters" in bad.content


def test_product_form_saves_hsn(client):
    owner(client)
    client.post(
        "/inventory/products/new/",
        {
            "sku": "TEA",
            "name": "Tea",
            "unit": "kg",
            "sale_price": "100",
            "cost_price": "50",
            "track_stock": "on",
            "reorder_level": "0",
            "min_order_qty": "0",
            "is_active": "on",
            "gst_hsn": "0902",
        },
    )
    tea = Product.objects.get(sku="TEA")
    assert ProductGst.objects.get(product_id=tea.pk).hsn == "0902"
    assert b"0902" in client.get(tea.get_absolute_url()).content


def test_tax_invoice_pdf_extras(gst18):
    from plugins.india_gst.services import pdf_extras

    tea = Product.objects.create(sku="TEA", name="Tea", sale_price=D("100"))
    ProductGst.objects.create(product_id=tea.pk, hsn="0902")
    buyer = customer(
        "Delhi Depot", state="07", gst="07AAACR5055K1Z" + gstin.check_character("07AAACR5055K1Z")
    )
    invoice = services.create_document(
        Kind.INVOICE, contact=buyer, lines=[{"product_id": tea.pk, "quantity": 2}], taxes=[gst18]
    )
    extras = pdf_extras(invoice)
    assert extras["title"] == "Tax invoice"
    assert extras["seller_lines"] == [f"GSTIN: {PUNE}"]
    assert extras["buyer_lines"][1] == "Place of supply: 07-Delhi"
    heading, value = extras["columns"][0]
    assert heading == "HSN/SAC" and value(invoice.lines.get()) == "0902"
    assert extras["notes"] == ["Amount in words: Rupees Two Hundred Thirty-Six Only"]
    assert pdf.render(invoice).startswith(b"%PDF")


def test_settings_page_adds_the_standard_rates(client):
    owner(client)
    assert b"Your registration" in client.get("/india_gst/").content
    client.post("/india_gst/", {"action": "rates"})
    client.post("/india_gst/", {"action": "rates"})  # twice: no duplicates
    assert sorted(TaxRate.objects.values_list("name", flat=True)) == [
        "GST 0%",
        "GST 12%",
        "GST 18%",
        "GST 28%",
        "GST 5%",
    ]
