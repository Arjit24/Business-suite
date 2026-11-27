import io
from decimal import Decimal

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from openpyxl import Workbook

from core.models import User
from core.modules import enable
from core.roles import Role, assign_role
from modules.inventory import services as stock
from modules.inventory.models import Product, StockLocation

pytestmark = pytest.mark.django_db


def csv_file(text, name="data.csv"):
    return SimpleUploadedFile(name, text.encode("utf-8"), content_type="text/csv")


def xlsx_file(rows, name="data.xlsx"):
    book = Workbook()
    for row in rows:
        book.active.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    return SimpleUploadedFile(name, buffer.getvalue())


def signed_in(client, role=Role.OWNER):
    user = User.objects.create_user("owner")
    assign_role(user, role)
    client.force_login(user)


def test_import_products_page(client):
    enable("inventory")
    signed_in(client)
    Product.objects.create(sku="TEA", name="Tea", sale_price=1)
    upload = csv_file("SKU,Name,Price,Track stock,Category\ntea,,2.50,,\nMUG,Mug,8,no,Kitchen\n")
    response = client.post("/inventory/products/import/", {"file": upload})
    assert b"1 added, 1 updated" in response.content
    tea = Product.objects.get(sku="TEA")
    assert (tea.name, tea.sale_price) == ("Tea", Decimal("2.50"))  # empty name kept
    assert Product.objects.get(sku="MUG").track_stock is False


def test_import_products_reports_bad_rows(client):
    enable("inventory")
    signed_in(client)
    upload = csv_file("sku,name,sale_price\nA,,1\nB,Bee,-5\n")
    response = client.post("/inventory/products/import/", {"file": upload})
    assert b"Nothing was imported" in response.content
    assert b"name is required" in response.content
    assert b"greater than or equal to 0" in response.content
    assert not Product.objects.exists()


def test_import_stock_counts(client):
    enable("inventory")
    signed_in(client)
    tea = Product.objects.create(sku="TEA", name="Tea")
    StockLocation.objects.create(name="Van")
    upload = xlsx_file([["sku", "quantity", "location"], ["TEA", 10, ""], ["TEA", 2, "van"]])
    response = client.post("/inventory/stock/import/", {"file": upload})
    assert b"2 updated" in response.content
    assert stock.on_hand(tea) == 12
    upload = csv_file("sku,quantity,location\nNOPE,1,\nTEA,1,Attic\n")
    response = client.post("/inventory/stock/import/", {"file": upload})
    assert (
        b"No product with SKU NOPE" in response.content
        and b"No location called Attic" in response.content
    )
