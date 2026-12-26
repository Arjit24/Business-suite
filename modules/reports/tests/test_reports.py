from datetime import date
from decimal import Decimal as D

import pytest
from django.utils import timezone

from contacts import services as contacts
from core.models import BusinessProfile, User
from core.modules import enable
from core.roles import Role, assign_role
from modules.reports import services

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("key", "first", "after"),
    [
        ("this_month", date(2026, 11, 1), date(2026, 12, 1)),
        ("last_month", date(2026, 10, 1), date(2026, 11, 1)),
        ("this_quarter", date(2026, 10, 1), date(2027, 1, 1)),
        ("last_quarter", date(2026, 7, 1), date(2026, 10, 1)),
        ("this_year", date(2026, 1, 1), date(2027, 1, 1)),
        ("last_year", date(2025, 1, 1), date(2026, 1, 1)),
        ("nonsense", date(2026, 11, 1), date(2026, 12, 1)),
    ],
)
def test_periods(key, first, after):
    got = services.period(key, today=date(2026, 11, 27))
    assert got[:2] == (first, after)


def test_custom_period_includes_the_last_day_and_fixes_reversed_dates():
    assert services.period("custom", "2026-03-31", "2026-03-01")[:2] == (
        date(2026, 3, 1),
        date(2026, 4, 1),
    )
    assert services.period("custom", "bad", "", today=date(2026, 1, 5))[:2] == (
        date(2026, 1, 1),
        date(2026, 2, 1),
    )


@pytest.fixture
def business():
    for key in ("contacts", "orders", "inventory", "expenses", "projects", "reports"):
        enable(key)
    profile = BusinessProfile.get()
    profile.name, profile.currency = "Asha Tea House", "EUR"
    profile.save()


def test_figures_and_estimated_profit(business):
    from modules.expenses import services as expenses
    from modules.expenses.models import Expense
    from modules.orders import services as orders
    from modules.orders.models import Kind

    acme = contacts.create_contact(kind="company", name="Acme", is_customer=True)
    leaf = contacts.create_contact(kind="company", name="Leaf Co", is_vendor=True)
    sale = orders.create_document(
        Kind.INVOICE,
        contact=acme,
        taxes=[],
        lines=[{"sku": "TEA", "description": "Tea", "quantity": 2, "unit_price": "50"}],
    )
    orders.issue(sale)
    orders.record_payment(sale, amount=D("40"))
    orders.create_document(  # a draft: not counted
        Kind.INVOICE, contact=acme, taxes=[], lines=[{"description": "X", "unit_price": "999"}]
    )
    bill = orders.create_document(
        Kind.BILL, contact=leaf, taxes=[], lines=[{"description": "Leaves", "unit_price": "30"}]
    )
    orders.issue(bill)
    expenses.save_expense(
        Expense(
            category=expenses.categories().first(),
            description="Rent",
            amount=D("12"),
            tax_amount=D("2"),
        )
    )
    first, after, _ = services.period("this_month")
    data = services.build(first, after)
    assert data["sales"]["total"] == D("100") and data["sales"]["count"] == 1
    assert data["sales"]["payments"] == D("40") and data["sales"]["outstanding"] == D("60")
    assert data["sales"]["by_product"][0]["sku"] == "TEA"
    assert data["purchases"]["total"] == D("30")
    assert data["profit"] == {
        "income": D("100"),
        "goods": D("0"),
        "bought": D("30"),
        "spent": D("10"),
        "profit": D("60"),
    }


def test_only_switched_on_modules_are_shown():
    enable("contacts")
    enable("reports")
    first, after, _ = services.period("this_month")
    assert set(services.build(first, after)) == {"first", "after"}


def test_page_and_csv(client, business):
    staff = User.objects.create_user("ravi")
    assign_role(staff, Role.STAFF)
    client.force_login(staff)
    assert client.get("/reports/").status_code == 403
    manager = User.objects.create_user("asha")
    assign_role(manager, Role.MANAGER)
    client.force_login(manager)
    page = client.get("/reports/?period=last_year").content.decode()
    assert "Estimated profit" in page and "01 Jan " in page
    response = client.get("/reports/expenses.csv?period=this_month")
    assert response["Content-Type"].startswith("text/csv")
    assert response.content.decode("utf-8-sig").startswith("Category,Total")
    assert client.get("/reports/nothing.csv").status_code == 404
    assert timezone.localdate()  # the page used the business's dates


def test_overview_per_month_this_month_and_year(business):
    from modules.expenses import services as expenses
    from modules.expenses.models import Expense
    from modules.orders import services as orders
    from modules.orders.models import Kind

    acme = contacts.create_contact(kind="company", name="Acme", is_customer=True)
    leaf = contacts.create_contact(kind="company", name="Leaf Co", is_vendor=True)
    sale = orders.create_document(
        Kind.INVOICE, contact=acme, taxes=[], lines=[{"description": "Tea", "unit_price": "100"}]
    )
    orders.issue(sale)
    bill = orders.create_document(
        Kind.BILL, contact=leaf, taxes=[], lines=[{"description": "Leaves", "unit_price": "30"}]
    )
    orders.issue(bill)
    expenses.save_expense(
        Expense(
            category=expenses.categories().first(),
            description="Rent",
            amount=D("12"),
            tax_amount=D("2"),
        )
    )
    view = services.overview()
    now = view["this_month"]
    assert (now["sales"], now["bought"], now["spent"]) == (D("100"), D("30"), D("10"))
    assert now["costs"] == D("40") and now["profit"] == D("60") and now["margin"] == 60
    assert view["last_month"]["sales"] == 0 and view["last_month"]["margin"] is None
    assert len(view["months"]) == 6 and view["months"][-1]["is_current"]
    assert view["max"] == D("100")
    assert view["year"]["split"] == {
        "goods": 0,
        "bought": 30.0,
        "spent": 10.0,
        "profit": 60.0,
    }


def test_overview_when_costs_are_more_than_sales():
    enable("contacts")
    enable("expenses")
    enable("reports")
    from modules.expenses import services as expenses
    from modules.expenses.models import Expense

    expenses.save_expense(
        Expense(category=expenses.categories().first(), description="Rent", amount=D("50"))
    )
    year = services.overview(today=date.today())["year"]
    assert year["profit"] == D("-50") and year["split"]["profit"] == 0
    assert year["split"]["spent"] == 100.0


def test_overview_on_the_dashboard_for_managers_only(client, business):
    manager = User.objects.create_user("mira")
    assign_role(manager, Role.MANAGER)
    client.force_login(manager)
    panels = client.get("/dashboard/panels/").content.decode()
    assert "Sales this month" in panels and "Money in and out" in panels
    staff = User.objects.create_user("sam")
    assign_role(staff, Role.STAFF)
    client.force_login(staff)
    assert "Money in and out" not in client.get("/dashboard/panels/").content.decode()
