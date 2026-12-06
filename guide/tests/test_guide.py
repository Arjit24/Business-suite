import pytest

from contacts import services as contacts
from core.hooks import HOOKS
from core.models import BusinessProfile, User
from core.modules import disable, enable
from core.roles import Role, assign_role
from guide import steps
from guide.models import Dismissal

pytestmark = pytest.mark.django_db

CARD = "/guide/card/"


def sign_in(client, role, name=None):
    user = User.objects.create_user(name or f"user-{role.name.lower() if role else 'none'}")
    assign_role(user, role)
    client.force_login(user)
    return user


def keys(user):
    return [s.key for s in steps.steps_for(user)]


def done(user):
    return {s.key: s.done for s in steps.steps_for(user)}


def fill_profile():
    profile = BusinessProfile.get()
    profile.name, profile.currency = "Asha Tea", "INR"
    profile.address_line1, profile.email = "1 Hill Road", "hello@example.com"
    profile.save()


def add_contact():
    return contacts.create_contact(kind="company", name="Acme Traders", is_customer=True)


def add_product():
    from modules.inventory.models import Product

    return Product.objects.create(sku="TEA-1", name="Assam")


def test_the_hook_is_known():
    assert "guide.steps" in HOOKS


def test_a_new_business_starts_with_the_profile(client):
    enable("contacts")
    owner = sign_in(client, Role.OWNER)
    found = steps.steps_for(owner)
    assert [s.key for s in found] == ["core.profile", "core.modules", "contacts.first", "core.team"]
    assert not any(s.done for s in found)
    assert [s.key for s in found if s.current] == ["core.profile"]


def test_switched_off_modules_add_nothing(client):
    enable("contacts")
    owner = sign_in(client, Role.OWNER)
    assert not [k for k in keys(owner) if k.split(".")[0] in ("orders", "inventory")]

    enable("inventory")
    enable("orders")
    found = keys(owner)
    assert found.index("inventory.first") < found.index("orders.first_sale")

    disable("orders")
    assert "orders.first_sale" not in keys(owner)


def test_steps_tick_off_as_data_appears(client):
    enable("contacts")
    owner = sign_in(client, Role.OWNER)
    assert not any(done(owner).values())

    add_contact()
    assert done(owner)["contacts.first"]
    fill_profile()
    assert done(owner)["core.profile"]
    enable("orders")
    assert done(owner)["core.modules"]
    User.objects.create_user("second")
    assert done(owner)["core.team"]
    assert [s.key for s in steps.steps_for(owner) if s.current] == ["orders.first_sale"]


def test_a_profile_without_an_address_is_not_done(client):
    owner = sign_in(client, Role.OWNER)
    profile = BusinessProfile.get()
    profile.currency = "INR"
    profile.save()
    assert not done(owner)["core.profile"]


def test_people_see_only_the_steps_they_may_do(client):
    enable("contacts")
    enable("orders")
    staff = sign_in(client, Role.STAFF)
    assert keys(staff) == ["contacts.first"]  # not the Owner's, nor making invoices
    nobody = User.objects.create_user("nobody")
    assert steps.guide_for(nobody) is None


def test_the_guide_goes_once_every_step_that_counts_is_done(client):
    enable("contacts")
    enable("inventory")
    owner = sign_in(client, Role.OWNER)
    assert steps.guide_for(owner)["done"] == 1  # Inventory is on: modules are chosen
    fill_profile()
    add_contact()
    assert steps.guide_for(owner) is not None
    add_product()
    assert not done(owner)["core.team"]  # optional
    assert steps.guide_for(owner) is None


def test_hide_and_show_the_guide(client):
    enable("contacts")
    owner = sign_in(client, Role.OWNER)
    page = client.get(CARD).content.decode()
    assert "Get started" in page and "Add your customers and vendors" in page

    assert client.post("/guide/hide/").status_code == 302
    assert Dismissal.objects.filter(user=owner).exists()
    assert "Get started" not in client.get(CARD).content.decode()
    page = client.get("/guide/")
    assert page.status_code == 200 and "Show on the dashboard" in page.content.decode()

    assert client.post("/guide/show/").status_code == 302
    assert not Dismissal.objects.exists()
    assert "Get started" in client.get(CARD).content.decode()


def test_hiding_is_for_one_person(client):
    enable("contacts")
    owner = sign_in(client, Role.OWNER)
    other = User.objects.create_user("other")
    assign_role(other, Role.OWNER)
    client.post("/guide/hide/")
    assert steps.guide_for(owner) is None
    assert steps.guide_for(other) is not None


def test_a_finished_guide_costs_nothing_until_a_module_comes_on(
    client, django_assert_max_num_queries
):
    enable("contacts")
    enable("inventory")
    sign_in(client, Role.OWNER)
    fill_profile()
    add_contact()
    add_product()
    assert client.get(CARD).content == b""  # finished: remembered for this session
    with django_assert_max_num_queries(7):  # session, user, modules: no steps
        assert client.get(CARD).content == b""
    enable("projects")
    assert "Start a project" in client.get(CARD).content.decode()


def test_hide_and_show_need_a_post(client):
    sign_in(client, Role.OWNER)
    assert client.get("/guide/hide/").status_code == 405
    assert client.get("/guide/show/").status_code == 405


def test_the_dashboard_loads_the_guide(client):
    enable("contacts")
    sign_in(client, Role.OWNER)
    assert CARD in client.get("/").content.decode()


def test_the_page_says_when_all_is_set(client):
    enable("contacts")
    enable("inventory")
    sign_in(client, Role.OWNER)
    fill_profile()
    add_contact()
    add_product()
    page = client.get("/guide/").content.decode()
    assert "All set" in page
    assert "Get started" not in client.get(CARD).content.decode()


def test_a_broken_step_hides_nothing_else(client, settings, monkeypatch):
    settings.SUITE_HOOKS_RAISE = False

    def broken():
        raise RuntimeError("boom")

    monkeypatch.setattr("contacts.guide.steps", broken)
    enable("contacts")
    owner = sign_in(client, Role.OWNER)
    assert keys(owner) == ["core.profile", "core.modules", "core.team"]


# --- empty lists say what to do next ------------------------------------------


def test_empty_contacts_offer_adding_and_importing(client):
    enable("contacts")
    sign_in(client, Role.OWNER)
    page = client.get("/contacts/").content.decode()
    assert "No contacts yet" in page and "/contacts/import/" in page
    assert "No contacts match" in client.get("/contacts/?q=zzz").content.decode()


def test_an_empty_invoice_list_asks_for_a_contact_first(client):
    enable("contacts")
    enable("orders")
    sign_in(client, Role.OWNER)
    page = client.get("/orders/invoices/").content.decode()
    assert "Add a contact first" in page
    add_contact()
    page = client.get("/orders/invoices/").content.decode()
    assert "Add a contact first" not in page and "New invoice" in page
