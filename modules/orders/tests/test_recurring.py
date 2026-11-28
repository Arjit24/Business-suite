from datetime import date, timedelta
from decimal import Decimal as D

import pytest
from django.core import mail

from contacts import services as contacts
from core import mailer
from core.models import BusinessProfile, User
from core.modules import enable
from core.roles import Role, assign_role
from modules.orders import recurring, services
from modules.orders.models import Document, Kind, RecurringInvoice, TaxRate

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def business(settings, tmp_path):
    settings.SUITE_EMAIL_CONFIG = tmp_path / "email.json"
    enable("contacts")
    enable("orders")
    profile = BusinessProfile.get()
    profile.name, profile.currency = "Asha Tea House", "EUR"
    profile.save()


@pytest.fixture
def rent():
    tenant = contacts.create_contact(
        kind="company", name="Corner Deli", is_customer=True, email="deli@example.com"
    )
    vat = TaxRate.objects.create(name="VAT", rate=D("20"))
    return services.create_document(
        Kind.INVOICE,
        contact=tenant,
        taxes=[vat],
        lines=[{"description": "Shop rent", "unit_price": "500"}],
        issue_date=date(2026, 1, 31),
        due_date=date(2026, 2, 14),
        reference="Unit 4",
    )


def schedule(rent, **fields):
    values = {"starts_on": date(2026, 1, 31), "every": "month", "interval": 1} | fields
    return recurring.save_schedule(RecurringInvoice(template=rent, **values))


@pytest.mark.parametrize(
    ("every", "interval", "n", "expected"),
    [
        ("month", 1, 1, date(2026, 2, 28)),  # the 31st in a short month: its last day
        ("month", 1, 2, date(2026, 3, 31)),  # and back to the 31st after it
        ("month", 1, 13, date(2027, 2, 28)),
        ("quarter", 1, 1, date(2026, 4, 30)),
        ("year", 1, 1, date(2027, 1, 31)),
        ("week", 2, 1, date(2026, 2, 14)),
        ("month", 3, 1, date(2026, 4, 30)),
    ],
)
def test_occurrences(every, interval, n, expected):
    plan = RecurringInvoice(starts_on=date(2026, 1, 31), every=every, interval=interval)
    assert recurring.occurrence(plan, n) == expected


def test_copies_are_made_when_due_with_the_same_lines_taxes_and_terms(rent):
    plan = schedule(rent)
    assert recurring.run(today=date(2026, 1, 30)) == []
    done = recurring.run(today=date(2026, 3, 1))  # catches up: Jan 31 and Feb 28
    assert len(done) == 2
    copies = Document.objects.filter(kind="invoice").exclude(pk=rent.pk).order_by("issue_date")
    first, second = copies
    assert (first.issue_date, first.due_date) == (date(2026, 1, 31), date(2026, 2, 14))
    assert (second.issue_date, second.due_date) == (date(2026, 2, 28), date(2026, 3, 14))
    assert second.total == D("600.00") and second.reference == "Unit 4"
    assert second.status == "draft" and [t.name for t in second.taxes.all()] == ["VAT"]
    plan.refresh_from_db()
    assert plan.made == 2 and plan.next_on == date(2026, 3, 31) and plan.last_document == second
    assert recurring.run(today=date(2026, 3, 1)) == []  # nothing twice


def test_issue_and_email(rent):
    mailer.save({"host": "smtp.example.com", "from_email": "a@asha.example"})
    schedule(rent, then="email")
    recurring.run(today=date(2026, 1, 31))
    made = Document.objects.exclude(pk=rent.pk).get()
    assert made.status == "issued" and made.emailed_at is not None
    assert mail.outbox[-1].to == ["deli@example.com"]


def test_email_problem_is_noted_but_the_invoice_is_kept(rent):
    plan = schedule(rent, then="email")  # email isn't set up
    recurring.run(today=date(2026, 1, 31))
    plan.refresh_from_db()
    assert plan.made == 1 and "wasn't emailed" in plan.last_error


def test_end_date_finishes_the_schedule(rent):
    plan = schedule(rent, ends_on=date(2026, 3, 15))
    recurring.run(today=date(2026, 6, 1))
    plan.refresh_from_db()
    assert plan.made == 2 and not plan.is_active


def test_paused_schedules_wait(rent):
    plan = schedule(rent)
    plan.is_active = False
    plan.save()
    assert recurring.run(today=date(2026, 6, 1)) == []


def test_rules(rent):
    with pytest.raises(recurring.RecurringError, match="ends before"):
        schedule(rent, ends_on=date(2025, 1, 1))
    quote = services.create_document(
        Kind.QUOTE, contact=rent.contact, taxes=[], lines=[{"description": "x", "unit_price": "1"}]
    )
    with pytest.raises(recurring.RecurringError, match="Only invoices"):
        recurring.save_schedule(RecurringInvoice(template=quote, starts_on=date(2026, 1, 1)))


def test_pages(client, rent):
    user = User.objects.create_user("asha")
    assign_role(user, Role.MANAGER)
    client.force_login(user)
    assert b"Repeat" in client.get(rent.get_absolute_url()).content
    response = client.post(
        f"/orders/{rent.pk}/repeat/",
        {"interval": "1", "every": "month", "starts_on": "2026-02-28", "then": "draft"},
    )
    assert response["Location"] == "/orders/recurring/"
    plan = RecurringInvoice.objects.get()
    page = client.get("/orders/recurring/").content.decode()
    assert "Corner Deli" in page and "28 Feb 2026" in page
    client.post(f"/orders/recurring/{plan.pk}/toggle/")
    plan.refresh_from_db()
    assert not plan.is_active
    client.post(f"/orders/recurring/{plan.pk}/toggle/", {"action": "delete"})
    assert not RecurringInvoice.objects.exists() and Document.objects.filter(pk=rent.pk).exists()
    assert timedelta(0) == timedelta(0)
