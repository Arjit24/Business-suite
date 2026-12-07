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


def test_dashboard_groups_modules_into_sections(client):
    for key in ("contacts", "orders", "reports"):
        enable(key)
    client.force_login(user_with(Role.OWNER, "asha"))
    panels = client.get("/dashboard/panels/").content.decode()
    glance, sales = panels.index(">At a glance</h2>"), panels.index(">Sales</h2>")
    assert glance < sales  # in DASHBOARD_SECTIONS order
    assert panels.index("Profit this month") < sales < panels.index("Invoiced this year")


def test_dashboard_leaves_out_sections_that_show_nothing(client):
    for key in ("contacts", "orders", "reports"):
        enable(key)
    client.force_login(user_with(Role.STAFF))  # can't see reports
    panels = client.get("/dashboard/panels/").content.decode()
    assert "At a glance" not in panels and ">Sales</h2>" in panels


def test_theme_is_applied_before_the_page_draws_and_can_be_picked(client):
    client.force_login(user_with(Role.STAFF))
    page = client.get("/").content.decode()
    head = page[: page.index("</head>")]
    assert 'localStorage.getItem("orvel-theme")' in head  # set before the stylesheet paints
    assert 'data-theme-value="dark"' in page and 'data-theme-value="system"' in page


def test_stylesheet_has_a_dark_theme_for_the_setting_and_the_choice():
    from pathlib import Path

    css = (Path(__file__).resolve().parents[2] / "static/suite/suite.css").read_text()
    assert ':root[data-theme="dark"] {' in css
    assert '@media (prefers-color-scheme: dark) {\n  :root:not([data-theme="light"]) {' in css
    # The two dark blocks set the same colours.
    first = css.split(':root[data-theme="dark"] {', 1)[1].split("}", 1)[0]
    second = css.split(':root:not([data-theme="light"]) {', 1)[1].split("}", 1)[0]
    assert sorted(line.strip() for line in first.splitlines() if line.strip()) == sorted(
        line.strip() for line in second.splitlines() if line.strip()
    )


def sidebar_foot(client):
    page = client.get("/").content.decode()
    return page.split('class="sidebar-foot"', 1)[1].split("</div>", 1)[0]


def test_sidebar_version_links_to_the_website(client, settings):
    client.force_login(user_with(Role.STAFF))
    settings.SUITE_WEBSITE_URL = "https://example.org/suite/"
    foot = sidebar_foot(client)
    assert 'href="https://example.org/suite/" target="_blank" rel="noopener"' in foot
    settings.SUITE_WEBSITE_URL = ""
    foot = sidebar_foot(client)
    assert "href=" not in foot and "Orvel" in foot
