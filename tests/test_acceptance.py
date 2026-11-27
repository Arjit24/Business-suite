"""Phase 0 acceptance test, following the plan's "done when" line:

a fresh install runs, you can create a business and an Owner, sign in, add
contacts, toggle a stub module, and every action shows up in the audit log.

Everything goes through HTTP requests, as a browser would, with the
first-run redirect switched on as in a real install.
"""

import pytest
from django.test import override_settings

from core import setup
from core.models import AuditEntry

PASSWORD = "correct-horse-battery-staple"


@pytest.fixture
def fresh_install():
    setup.forget()
    with override_settings(SUITE_REQUIRE_SETUP=True):
        yield
    setup.forget()


def csrf_post(client, url, data, **kwargs):
    """POST like a browser: fetch the form first so the CSRF cookie is set."""
    client.get(url)
    token = client.cookies["csrftoken"].value
    return client.post(url, {**data, "csrfmiddlewaretoken": token}, **kwargs)


@pytest.mark.django_db
def test_phase0_done_when(fresh_install):
    from django.test import Client

    browser = Client(enforce_csrf_checks=True)

    # 1. A fresh install sends everyone to the setup wizard.
    assert browser.get("/").url == "/setup/"
    assert browser.get("/contacts/").url == "/setup/"

    # 2. Create the business and the Owner; the wizard signs her in.
    response = csrf_post(
        browser,
        "/setup/",
        {
            "business_name": "Asha Tea House",
            "currency": "INR",
            "timezone": "Asia/Kolkata",
            "username": "asha",
            "first_name": "Asha",
            "email": "",
            "password1": PASSWORD,
            "password2": PASSWORD,
        },
        follow=True,
    )
    assert b"Asha Tea House is ready." in response.content
    assert browser.get("/setup/").status_code == 404  # can't run twice

    # 3. Sign out, then sign in again through the real sign-in form.
    csrf_post(browser, "/accounts/logout/", {})
    assert browser.get("/").url.startswith("/accounts/login/")
    response = csrf_post(
        browser, "/accounts/login/", {"username": "Asha", "password": PASSWORD}, follow=True
    )
    assert b"<small>asha" in response.content  # the user menu
    assert b"<span>Contacts</span>" in response.content  # switched on by setup

    # 4. Add a company and a person who works there.
    csrf_post(browser, "/contacts/new/", {"kind": "company", "name": "Acme Traders"})
    company_id = browser.get("/contacts/", {"q": "acme"}).context["page"].object_list[0].pk
    response = csrf_post(
        browser,
        "/contacts/new/",
        {"kind": "person", "name": "Ravi Kumar", "company": company_id, "is_customer": "on"},
        follow=True,
    )
    assert b"Added Ravi Kumar." in response.content
    listed = {c.name for c in browser.get("/contacts/").context["page"].object_list}
    assert listed == {"Acme Traders", "Ravi Kumar"}

    # 5. Switch a stub module on, use it, and switch it off again.
    assert browser.get("/crm/").status_code == 404
    response = csrf_post(
        browser, "/settings/modules/", {"key": "crm", "action": "enable"}, follow=True
    )
    assert b"CRM is on." in response.content
    assert browser.get("/crm/").status_code == 200
    csrf_post(browser, "/settings/modules/", {"key": "crm", "action": "disable"})
    assert browser.get("/crm/").status_code == 404

    # 6. Every action is in the audit log, and the Owner can see it there.
    log = [
        (e.action, e.object_type, e.object_label, e.actor_label)
        for e in AuditEntry.objects.order_by("created_at")
    ]
    expected = [
        ("create", "core.businessprofile", "Asha Tea House", ""),  # by setup ("system")
        ("create", "core.user", "Asha", ""),
        ("update", "core.user", "Asha", ""),  # role: Owner
        ("create", "core.modulestate", "contacts", ""),
        ("login", "core.user", "Asha", "asha"),
        ("logout", "core.user", "Asha", "asha"),
        ("login", "core.user", "Asha", "asha"),
        ("create", "contacts.contact", "Acme Traders", "asha"),
        ("create", "contacts.contact", "Ravi Kumar", "asha"),
        ("create", "core.modulestate", "crm", "asha"),
        ("update", "core.modulestate", "crm", "asha"),
    ]
    assert [row for row in log if row in expected] == expected, log
    switch_off = AuditEntry.objects.filter(object_label="crm").order_by("created_at").last()
    assert switch_off.changes == {"enabled": [True, False]}
    assert PASSWORD not in str(list(AuditEntry.objects.values("changes")))

    page = browser.get("/settings/audit/", {"user": "asha"})
    shown = {(e.action, e.object_label) for e in page.context["page"].object_list}
    assert {("create", "Ravi Kumar"), ("update", "crm"), ("login", "Asha")} <= shown
