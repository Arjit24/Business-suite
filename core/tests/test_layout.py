import pytest

from core.models import BusinessProfile, User
from core.modules import enable, menu_for
from core.roles import Role, assign_role

pytestmark = pytest.mark.django_db


def user_with(role, name="ravi"):
    user = User.objects.create_user(name)
    assign_role(user, role)
    return User.objects.get(pk=user.pk)  # fresh permission cache


def labels(user):
    return [item["label"] for item in menu_for(user)]


def test_menu_empty_when_nothing_is_on():
    assert labels(user_with(Role.OWNER)) == []


def test_menu_shows_only_enabled_modules():
    enable("contacts")
    enable("inventory")
    assert labels(user_with(Role.OWNER)) == ["Contacts", "Inventory"]


def test_menu_hides_modules_without_permission():
    enable("contacts")
    enable("orders")
    assert labels(user_with(Role.STAFF)) == ["Contacts", "Sales", "Purchases"]
    assert labels(user_with(None, "nobody")) == []


def test_menu_respects_changed_permissions():
    from django.contrib.auth.models import Group, Permission

    enable("contacts")
    Group.objects.get(name="Staff").permissions.remove(
        Permission.objects.get(codename="view_contacts")
    )
    assert labels(user_with(Role.STAFF)) == []


def test_menu_empty_for_signed_out_users():
    from django.contrib.auth.models import AnonymousUser

    enable("contacts")
    assert menu_for(AnonymousUser()) == []


def test_page_shows_business_name_menu_and_messages(client):
    BusinessProfile.objects.create(name="Asha Tea")
    enable("contacts")
    client.force_login(user_with(Role.STAFF))
    body = client.get("/contacts/").content.decode()
    assert "<span>Asha Tea</span>" in body
    assert '<a href="/contacts/" aria-current="page">All contacts</a>' in body
    assert "/static/vendor/htmx/htmx.min.js" in body
    assert "/static/vendor/lucide/sprite.svg#" in body
    assert "Business profile" not in body  # Owners only


def test_owner_sees_business_profile_link(client):
    client.force_login(user_with(Role.OWNER))
    assert b'href="/settings/business/"' in client.get("/").content


def test_rendering_a_page_does_not_create_the_profile(client):
    client.force_login(user_with(Role.STAFF))
    client.get("/")
    assert not BusinessProfile.objects.exists()


def test_login_page_uses_the_layout_without_a_menu(client):
    body = client.get("/accounts/login/").content.decode()
    assert "suite.css" in body
    assert 'class="sidebar"' not in body


def test_login_page_links_to_the_website(client, settings):
    settings.SUITE_WEBSITE_URL = "https://example.org/suite/"
    body = client.get("/accounts/login/").content.decode()
    assert 'href="https://example.org/suite/"' in body


def test_no_website_link_when_unset(client, settings):
    settings.SUITE_WEBSITE_URL = ""
    body = client.get("/accounts/login/").content.decode()
    assert "Orvel " in body
    assert 'rel="noopener"' not in body


def test_each_module_has_its_colour(client):
    from core.modules import quick_actions_for

    enable("contacts")
    enable("orders")
    owner = user_with(Role.OWNER, "asha")
    tones = {group["label"]: group["tone"] for group in menu_for(owner)}
    assert tones == {"Contacts": "contacts", "Sales": "orders", "Purchases": "purchases"}
    actions = {a["label"]: a["tone"] for a in quick_actions_for(owner)}
    assert actions["New purchase order"] == "purchases" and actions["New invoice"] == "orders"
    client.force_login(owner)
    page = client.get("/orders/purchase-orders/").content.decode()
    assert 'class="main tone-purchases"' in page  # the page takes its section's colour
    assert 'class="nav-group tone-contacts' in page
    assert 'hx-get="/dashboard/panels/"' in client.get("/").content.decode()  # loads after
    home = client.get("/dashboard/panels/").content.decode()
    assert '<div class="tone-orders" style="display:contents">' in home
