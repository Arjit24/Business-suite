from datetime import timedelta
from unittest import mock

import pytest
from django.utils import timezone

from core.models import AuditEntry, User
from core.modules import enable, enabled_keys
from core.roles import Role, assign_role

pytestmark = pytest.mark.django_db

MODULES = "/settings/modules/"
AUDIT = "/settings/audit/"


def sign_in(client, role, name=None):
    user = User.objects.create_user(name or f"user-{role.name.lower() if role else 'none'}")
    assign_role(user, role)
    client.force_login(user)
    return user


# --- who can open them ------------------------------------------------------


@pytest.mark.parametrize(
    ("role", "modules_status", "audit_status"),
    [
        (None, 403, 403),
        (Role.STAFF, 403, 403),
        (Role.MANAGER, 403, 200),
        (Role.OWNER, 200, 200),
    ],
)
def test_permissions(client, role, modules_status, audit_status):
    sign_in(client, role)
    assert client.get(MODULES).status_code == modules_status
    post = client.post(MODULES, {"key": "inventory", "action": "enable"})
    assert post.status_code == (302 if modules_status == 200 else 403)
    assert client.get(AUDIT).status_code == audit_status


def test_signed_out_go_to_login(client):
    assert client.get(MODULES).url.startswith("/accounts/login/")
    assert client.get(AUDIT).url.startswith("/accounts/login/")


def test_staff_cannot_switch_modules(client):
    sign_in(client, Role.STAFF)
    client.post(MODULES, {"key": "contacts", "action": "enable"})
    assert enabled_keys() == set()


def test_user_menu_links_follow_roles(client):
    sign_in(client, Role.MANAGER)
    body = client.get("/").content.decode()
    assert 'href="/settings/audit/"' in body and 'href="/settings/modules/"' not in body


# --- switching modules ------------------------------------------------------


def test_page_lists_every_module_with_dependencies(client):
    sign_in(client, Role.OWNER)
    rows = {r["manifest"].key: r for r in client.get(MODULES).context["rows"]}
    assert set(rows) == {
        "contacts",
        "crm",
        "orders",
        "inventory",
        "projects",
        "expenses",
        "appointments",
        "people",
        "leave",
        "reports",
        "india_gst",
    }
    assert rows["orders"]["depends_on"] == ["Contacts"]
    assert set(rows["contacts"]["needed_by"]) == {
        "CRM",
        "Orders",
        "Projects",
        "Expenses",
        "Appointments",
        "India GST",
    }


def test_switch_on_and_off_through_the_page(client):
    sign_in(client, Role.OWNER)
    response = client.post(MODULES, {"key": "contacts", "action": "enable"}, follow=True)
    assert b"Contacts is on." in response.content
    client.post(MODULES, {"key": "orders", "action": "enable"})
    assert enabled_keys() == {"contacts", "orders"}
    client.post(MODULES, {"key": "orders", "action": "disable"})
    assert enabled_keys() == {"contacts"}


def test_dependency_errors_are_shown(client):
    sign_in(client, Role.OWNER)
    body = client.post(MODULES, {"key": "orders", "action": "enable"}, follow=True).content
    assert b"Turn on Contacts before Orders." in body
    enable("contacts")
    enable("orders")
    body = client.post(MODULES, {"key": "contacts", "action": "disable"}, follow=True).content
    assert b"Turn off Orders before Contacts." in body
    assert enabled_keys() == {"contacts", "orders"}


def test_unknown_module_is_an_error_not_a_crash(client):
    sign_in(client, Role.OWNER)
    body = client.post(MODULES, {"key": "nope", "action": "enable"}, follow=True).content
    assert b"no module called" in body


def test_switching_through_the_page_is_audited(client):
    owner = sign_in(client, Role.OWNER, "asha")
    client.post(MODULES, {"key": "inventory", "action": "enable"})
    entry = AuditEntry.objects.get(object_type="core.modulestate")
    assert (entry.actor_id, entry.changes["enabled"]) == (owner.pk, [None, True])


# --- audit log page ---------------------------------------------------------


@pytest.fixture
def history(client):
    """Signed in as Owner asha; entries by asha (10 days ago), ravi (yesterday), system (now)."""
    asha = sign_in(client, Role.OWNER, "asha")
    ravi = User.objects.create_user("ravi")
    now = timezone.now()
    for actor, object_type, label, days_ago in [
        (asha, "contacts.contact", "Acme old", 10),
        (ravi, "contacts.contact", "Acme new", 1),
        (None, "core.modulestate", "inventory", 0),
    ]:
        # created_at is auto_now_add, so move the clock rather than the field.
        with mock.patch("django.utils.timezone.now", return_value=now - timedelta(days=days_ago)):
            AuditEntry.objects.create(
                actor_id=actor.pk if actor else None,
                actor_label=actor.username if actor else "",
                action=AuditEntry.Action.UPDATE,
                object_type=object_type,
                object_label=label,
                changes={"phone": ["1", "2"]},
            )
    return now


def labels(response):
    return [e.object_label for e in response.context["page"].object_list]


def test_audit_lists_newest_first(client, history):
    found = labels(client.get(AUDIT))
    assert found.index("inventory") < found.index("Acme new") < found.index("Acme old")


def test_audit_filter_by_user(client, history):
    assert set(labels(client.get(AUDIT, {"user": "ravi"}))) == {"Acme new"}
    system = set(labels(client.get(AUDIT, {"user": "-"})))
    assert "inventory" in system and "Acme new" not in system


def test_audit_filter_by_object_type(client, history):
    found = set(labels(client.get(AUDIT, {"object_type": "contacts.contact"})))
    assert found == {"Acme old", "Acme new"}


def test_audit_filter_by_date(client, history):
    day = (history - timedelta(days=5)).date().isoformat()
    newer = set(labels(client.get(AUDIT, {"date_from": day})))
    older = set(labels(client.get(AUDIT, {"date_to": day})))
    assert "Acme old" not in newer and {"Acme new", "inventory"} <= newer
    assert older == {"Acme old"}


def test_audit_filters_combine_and_show_choices(client, history):
    response = client.get(AUDIT, {"user": "asha", "object_type": "contacts.contact"})
    assert labels(response) == ["Acme old"]
    form = response.context["form"]
    assert ("ravi", "ravi") in form.fields["user"].choices
    assert ("core.modulestate", "core.modulestate") in form.fields["object_type"].choices


def test_audit_bad_filter_values_are_ignored(client, history):
    response = client.get(AUDIT, {"date_from": "not-a-date"})
    assert response.status_code == 200


def test_audit_is_paged_and_keeps_filters(client):
    sign_in(client, Role.OWNER, "asha")
    AuditEntry.objects.bulk_create(
        AuditEntry(action="update", object_type="x.thing", object_label=f"thing {i}")
        for i in range(60)
    )
    response = client.get(AUDIT, {"object_type": "x.thing"})
    assert len(response.context["page"].object_list) == 50
    assert b"?object_type=x.thing&page=2" in response.content
    assert (
        len(client.get(AUDIT, {"object_type": "x.thing", "page": 2}).context["page"].object_list)
        == 10
    )


def test_audit_page_is_read_only(client, history):
    assert client.post(AUDIT, {}).status_code == 405
    body = client.get(AUDIT, {"object_type": "contacts.contact"}).content.decode()
    assert "<strong>phone</strong>: 1 → 2" in body
