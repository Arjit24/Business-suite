"""Acceptance test for Orders, Inventory and CRM, through HTTP requests with
CSRF checks, as a browser would: a new business sells from stock, gets paid,
wins a deal from a lead, and takes a backup. Every step is audited.
"""

import io
import zipfile
from decimal import Decimal

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, override_settings

from core import setup
from core.models import AuditEntry

PASSWORD = "correct-horse-battery-staple"


@pytest.fixture
def browser():
    setup.forget()
    with override_settings(SUITE_REQUIRE_SETUP=True):
        yield Client(enforce_csrf_checks=True)
    setup.forget()


def post(browser, url, data=None, **kwargs):
    browser.get(url if "?" not in url else url.split("?")[0])
    token = browser.cookies["csrftoken"].value
    return browser.post(url, {**(data or {}), "csrfmiddlewaretoken": token}, **kwargs)


def lines(*rows):
    data = {
        "lines-TOTAL_FORMS": str(len(rows)),
        "lines-INITIAL_FORMS": "0",
        "lines-MIN_NUM_FORMS": "0",
        "lines-MAX_NUM_FORMS": "1000",
    }
    for i, row in enumerate(rows):
        data.update({f"lines-{i}-{key}": value for key, value in row.items()})
    return data


@pytest.mark.django_db
def test_sell_from_stock_get_paid_and_win_a_deal(browser):
    from contacts.models import Contact
    from modules.crm.models import Deal, Stage
    from modules.inventory import services as stock
    from modules.inventory.models import Product
    from modules.orders.models import Document, TaxRate

    # A new business with its Owner; switch on the modules.
    post(
        browser,
        "/setup/",
        {
            "business_name": "Asha Tea House",
            "currency": "EUR",
            "timezone": "Europe/Paris",
            "username": "asha",
            "first_name": "Asha",
            "email": "",
            "password1": PASSWORD,
            "password2": PASSWORD,
        },
    )
    for key in ("inventory", "orders", "crm"):
        response = post(
            browser, "/settings/modules/", {"key": key, "action": "enable"}, follow=True
        )
        assert response.status_code == 200
    assert browser.get("/orders/").status_code == 302  # to the invoice list

    # Products and opening stock from a spreadsheet.
    upload = SimpleUploadedFile("products.csv", b"sku,name,price,cost\nTEA,Assam tea,8.50,4\n")
    assert b"1 added" in post(browser, "/inventory/products/import/", {"file": upload}).content
    upload = SimpleUploadedFile("stock.csv", b"sku,quantity\nTEA,20\n")
    assert b"1 updated" in post(browser, "/inventory/stock/import/", {"file": upload}).content
    tea = Product.objects.get(sku="TEA")
    assert stock.on_hand(tea) == 20

    # A tax rate, a customer, and a quote → order → invoice.
    post(
        browser,
        "/orders/settings/taxes/new/",
        {"name": "VAT", "rate": "20", "is_default": "on", "is_active": "on", "sort_order": "0"},
    )
    post(
        browser, "/contacts/new/", {"kind": "company", "name": "Acme Traders", "is_customer": "on"}
    )
    acme = Contact.objects.get(name="Acme Traders")
    vat = TaxRate.objects.get()
    response = post(
        browser,
        "/orders/quotes/new/",
        {
            "contact": acme.pk,
            "issue_date": "2026-11-26",
            "due_date": "",
            "reference": "",
            "terms": "",
            "notes": "",
            "taxes": [f"rate:{vat.pk}"],
            "save": "1",
            **lines({"product": str(tea.pk), "quantity": "5"}),
        },
    )
    quote = Document.objects.get(kind="quote")
    assert response["Location"] == quote.get_absolute_url()
    assert quote.total == Decimal("51.00")  # 5 × 8.50 + 20% VAT
    post(browser, f"/orders/{quote.pk}/make/sales-orders/")
    order = Document.objects.get(kind="order")
    post(browser, f"/orders/{order.pk}/do/fulfil/")
    assert stock.on_hand(tea) == 15
    post(browser, f"/orders/{order.pk}/make/invoices/")
    invoice = Document.objects.get(kind="invoice")
    post(browser, f"/orders/{invoice.pk}/do/issue/")
    post(
        browser,
        f"/orders/{invoice.pk}/payments/new/",
        {"date": "2026-11-26", "amount": "51.00", "method": "bank", "reference": "TRF 1"},
    )
    invoice.refresh_from_db()
    assert invoice.status_label == "Paid" and stock.on_hand(tea) == 15
    assert browser.get(f"/orders/{invoice.pk}/pdf/").content.startswith(b"%PDF")

    # A lead with a deal, won on the board, turned into a quote.
    post(
        browser,
        "/crm/leads/new/",
        {"name": "Blue Cafe", "kind": "company", "deal_title": "Tea for 3 shops", "value": "1800"},
    )
    deal = Deal.objects.get()
    won = Stage.objects.get(name="Won")
    post(browser, f"/crm/deals/{deal.pk}/move/", {"stage": won.pk})
    assert Contact.objects.get(name="Blue Cafe").is_customer
    response = post(browser, f"/crm/deals/{deal.pk}/quote/")
    new_quote = Document.objects.get(kind="quote", contact__name="Blue Cafe")
    assert response["Location"] == new_quote.get_absolute_url()

    # A backup of all of it.
    response = post(browser, "/settings/backup/", {"action": "backup"})
    archive = zipfile.ZipFile(io.BytesIO(b"".join(response.streaming_content)))
    assert {"manifest.json", "data.json"} <= set(archive.namelist())

    # Everyone's actions are in the audit log, by the Owner.
    done = set(AuditEntry.objects.filter(actor_label="asha").values_list("action", "object_type"))
    assert {
        ("import", "inventory.product"),
        ("create", "orders.document"),
        ("update", "orders.document"),
        ("create", "orders.payment"),
        ("create", "inventory.stockmovement"),
        ("create", "crm.deal"),
        ("update", "crm.deal"),
        ("backup", "backup"),
    } <= done
