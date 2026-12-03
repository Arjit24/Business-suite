import io
from datetime import timedelta
from decimal import Decimal as D

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.utils import timezone

from contacts import services as contacts
from core.models import AuditEntry, BusinessProfile, User
from core.modules import disable, enable
from core.roles import Role, assign_role
from modules.expenses import services
from modules.expenses.models import Category, Expense

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def modules_on(tmp_path):
    enable("contacts")
    enable("orders")
    enable("expenses")
    profile = BusinessProfile.get()
    profile.name, profile.currency = "Asha Tea House", "EUR"
    profile.save()
    with override_settings(MEDIA_ROOT=tmp_path):
        yield


def person(name, role):
    user = User.objects.create_user(name)
    assign_role(user, role)
    return User.objects.get(pk=user.pk)


def spend(amount="10", user=None, days_ago=0, **fields):
    category = fields.pop("category", None) or services.categories().first()
    return services.save_expense(
        Expense(
            date=timezone.localdate() - timedelta(days=days_ago),
            category=category,
            description=fields.pop("description", "Milk"),
            amount=D(amount),
            **fields,
        ),
        user=user,
    )


def png_bytes():
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), "white").save(buffer, "PNG")
    return buffer.getvalue()


def test_default_categories_are_made_once():
    assert services.categories().count() == len(services.DEFAULT_CATEGORIES)
    assert services.categories().count() == len(services.DEFAULT_CATEGORIES)


def test_rules_for_saving():
    with pytest.raises(services.ExpenseError, match="tax can't be more"):
        spend("10", tax_amount=D("11"))
    with pytest.raises(services.ExpenseError, match="customer"):
        spend("10", billable=True)
    customer = contacts.create_contact(name="Acme", is_customer=True)
    plain = spend("10", customer=customer)  # not billable: the customer is dropped
    assert plain.customer is None


def test_summary_and_charts():
    services.categories()  # the defaults
    spend("100", category=Category.objects.get(name="Supplies"))
    spend("40", category=Category.objects.get(name="Rent"))
    last_month = services.add_months(services.month_start(), -1)
    spend("70", days_ago=(timezone.localdate() - last_month).days)
    numbers = services.summary()
    assert numbers["this_month"] == D("140") and numbers["last_month"] == D("70")
    assert numbers["change"] == 100
    months = services.by_month()
    assert [m["total"] for m in months[-2:]] == [D("70"), D("140")] and len(months) == 6
    this_month = services.month_start()
    split = services.by_category(this_month, services.add_months(this_month, 1))
    assert split == [{"name": "Supplies", "total": D("100")}, {"name": "Rent", "total": D("40")}]


def test_receipts_must_be_pictures_or_pdfs():
    from django.core.exceptions import ValidationError

    services.check_receipt(SimpleUploadedFile("r.png", png_bytes()))
    services.check_receipt(SimpleUploadedFile("r.pdf", b"%PDF-1.7 ..."))
    with pytest.raises(ValidationError, match="photo or a PDF"):
        services.check_receipt(SimpleUploadedFile("r.png", b"<html><script>alert(1)</script>"))


def test_invoicing_billable_expenses():
    from modules.orders import services as orders

    customer = contacts.create_contact(kind="company", name="Acme", is_customer=True)
    spend("25.50", billable=True, customer=customer, description="Courier")
    spend("12", billable=True, customer=customer, description="Parking")
    groups = services.unbilled_by_customer()
    assert groups[0]["customer"] == customer and groups[0]["total"] == D("37.50")
    made = services.invoice_expenses(customer.pk)
    invoice = orders.get_document(made["id"])
    assert invoice.total == D("37.50") and invoice.lines.count() == 2
    assert not services.unbilled_by_customer()
    expense = Expense.objects.get(description="Courier")
    assert expense.is_invoiced and expense.invoice_label == made["label"]
    with pytest.raises(services.ExpenseError, match="on an invoice"):
        services.save_expense(expense)
    with pytest.raises(services.ExpenseError, match="on an invoice"):
        services.delete_expense(expense)
    assert AuditEntry.objects.filter(object_type="expenses.expense", action="update").count() == 2
    disable("orders")
    with pytest.raises(services.ExpenseError, match="Switch on Orders"):
        services.invoice_expenses(customer.pk)


# --- pages -----------------------------------------------------------------------


def test_staff_record_and_see_only_their_own(client):
    staff, other = person("ravi", Role.STAFF), person("mia", Role.STAFF)
    theirs = spend("5", user=other, description="Mia's taxi")
    client.force_login(staff)
    response = client.post(
        "/expenses/new/",
        {
            "date": timezone.localdate().isoformat(),
            "category": services.categories().first().pk,
            "description": "Printer paper",
            "amount": "8.40",
            "tax_amount": "1.40",
            "method": "card",
            "receipt": SimpleUploadedFile("receipt.png", png_bytes(), content_type="image/png"),
        },
    )
    mine = Expense.objects.get(description="Printer paper")
    assert response["Location"] == mine.get_absolute_url() and mine.recorded_by == staff
    assert mine.receipt.name.startswith("expenses/") and "receipt" not in mine.receipt.name
    page = client.get("/expenses/").content.decode()
    assert "Printer paper" in page and "Mia&#x27;s taxi" not in page
    assert client.get(theirs.get_absolute_url()).status_code == 404
    assert client.get(f"/expenses/{theirs.pk}/receipt/").status_code == 404
    receipt = client.get(f"/expenses/{mine.pk}/receipt/")
    assert receipt.status_code == 200 and receipt["X-Content-Type-Options"] == "nosniff"
    assert client.get("/expenses/to-invoice/").status_code == 403


def test_a_fake_receipt_is_refused(client):
    client.force_login(person("ravi", Role.STAFF))
    response = client.post(
        "/expenses/new/",
        {
            "date": timezone.localdate().isoformat(),
            "category": services.categories().first().pk,
            "description": "Sneaky",
            "amount": "1",
            "tax_amount": "0",
            "method": "cash",
            "receipt": SimpleUploadedFile(
                "x.png", b"<svg onload=alert(1)>", content_type="image/png"
            ),
        },
    )
    assert response.status_code == 200 and b"photo or a PDF" in response.content
    assert not Expense.objects.exists()


def test_manager_sees_everything_and_exports(client):
    spend("5", user=person("mia", Role.STAFF), description="Taxi")
    client.force_login(person("asha", Role.MANAGER))
    assert b"Taxi" in client.get("/expenses/").content
    text = client.get("/expenses/export/").content.decode("utf-8-sig")
    assert text.splitlines()[0].startswith("Date,Category,Description,Amount")
    assert "Taxi" in text


def test_dashboard_tile(client):
    spend("12.30")
    client.force_login(person("asha", Role.MANAGER))
    content = client.get("/dashboard/panels/").content.decode()
    assert "Spent this month" in content and "€12</span>" in content  # whole euros on the dashboard
