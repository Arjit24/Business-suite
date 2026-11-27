from datetime import timedelta
from decimal import Decimal as D

import pytest
from django.core import mail
from django.core.management import call_command
from django.utils import timezone

from contacts import services as contacts
from core import daily, mailer
from core.models import AuditEntry, BusinessProfile, User
from core.modules import enable
from core.roles import Role, assign_role

pytestmark = pytest.mark.django_db
CONFIG = {
    "host": "smtp.example.com",
    "port": "587",
    "security": "starttls",
    "username": "accounts",
    "password": "app-password",
    "from_email": "accounts@asha.example",
    "from_name": "Asha Tea House",
    "overdue_days": 7,
    "followups": True,
}


@pytest.fixture(autouse=True)
def business(settings, tmp_path):
    settings.SUITE_EMAIL_CONFIG = tmp_path / "email.json"
    settings.SUITE_DAILY_STATE = tmp_path / "daily.json"
    for key in ("contacts", "orders", "crm"):
        enable(key)
    profile = BusinessProfile.get()
    profile.name, profile.currency = "Asha Tea House", "EUR"
    profile.save()


def owner(client):
    user = User.objects.create_user("asha", email="asha@asha.example")
    assign_role(user, Role.OWNER)
    client.force_login(user)
    return user


# --- the mailer ------------------------------------------------------------------


def test_needs_settings_and_good_addresses():
    with pytest.raises(mailer.MailError, match="Set up email first"):
        mailer.send(to=["a@b.example"], subject="Hi", body="x")
    assert mailer.clean_addresses("a@b.example; Bee <b@c.example>, ") == [
        "a@b.example",
        "b@c.example",
    ]
    with pytest.raises(mailer.MailError, match="isn't an email address"):
        mailer.clean_addresses("not-an-address")


def test_settings_page_saves_keeps_password_and_sends_a_test(client):
    owner(client)
    data = {"action": "save", **{k: v for k, v in CONFIG.items() if k != "followups"}}
    client.post("/settings/email/", data | {"followups": "on"})
    saved = mailer.load()
    assert saved["password"] == "app-password" and saved["followups"] is True
    assert oct(mailer.config_path().stat().st_mode & 0o777) == "0o600"
    client.post("/settings/email/", data | {"password": ""})  # empty: keep the saved one
    assert mailer.load()["password"] == "app-password"
    assert "app-password" not in str(
        AuditEntry.objects.filter(object_type="email_settings").values()
    )
    client.post("/settings/email/", {"action": "test", "to": "asha@asha.example"})
    assert mail.outbox[-1].subject == "Test email from Business Suite"
    assert mail.outbox[-1].from_email == "Asha Tea House <accounts@asha.example>"


def test_settings_page_is_for_owners_only(client):
    user = User.objects.create_user("ravi")
    assign_role(user, Role.MANAGER)
    client.force_login(user)
    assert client.get("/settings/email/").status_code == 403


# --- emailing documents -------------------------------------------------------------


def customer(email="buyer@acme.example"):
    return contacts.create_contact(kind="company", name="Acme", is_customer=True, email=email)


def test_email_a_quote_with_its_pdf_and_mark_it_sent(client):
    from modules.orders import services
    from modules.orders.models import Kind

    mailer.save(CONFIG)
    owner(client)
    quote = services.create_document(
        Kind.QUOTE, contact=customer(), taxes=[], lines=[{"description": "Tea", "unit_price": "10"}]
    )
    page = client.get(f"/orders/{quote.pk}/email/").content.decode()
    assert "buyer@acme.example" in page and "Quote Q-0001 from Asha Tea House" in page
    response = client.post(
        f"/orders/{quote.pk}/email/",
        {"to": "buyer@acme.example", "subject": "Your quote", "message": "Attached."},
    )
    assert response["Location"] == quote.get_absolute_url()
    sent = mail.outbox[-1]
    assert sent.to == ["buyer@acme.example"] and sent.attachments[0][0] == "Q-0001.pdf"
    assert sent.attachments[0][1].startswith(b"%PDF")
    quote.refresh_from_db()
    assert quote.status == "sent" and quote.emailed_at is not None
    assert AuditEntry.objects.filter(
        object_id=str(quote.pk), changes__emailed_to="buyer@acme.example"
    ).exists()


def test_a_draft_invoice_isnt_emailed(client):
    from modules.orders import services
    from modules.orders.models import Kind

    mailer.save(CONFIG)
    owner(client)
    draft = services.create_document(
        Kind.INVOICE,
        contact=customer(),
        taxes=[],
        lines=[{"description": "Tea", "unit_price": "10"}],
    )
    client.post(f"/orders/{draft.pk}/email/", {"to": "x@y.example", "subject": "s", "message": "m"})
    assert not mail.outbox


# --- daily jobs -----------------------------------------------------------------------


def overdue_invoice(contact, days=10):
    from modules.orders import services
    from modules.orders.models import Kind

    today = timezone.localdate()
    invoice = services.create_document(
        Kind.INVOICE,
        contact=contact,
        taxes=[],
        lines=[{"description": "Tea", "unit_price": "50"}],
        issue_date=today - timedelta(days=days + 30),
        due_date=today - timedelta(days=days),
    )
    return services.issue(invoice)


def test_overdue_reminders_every_n_days():
    from modules.orders import emails
    from modules.orders.models import Document

    mailer.save(CONFIG)
    late = overdue_invoice(customer())
    overdue_invoice(contacts.create_contact(name="No email", is_customer=True))
    done = emails.send_reminders()
    assert done == [f"Reminded Acme about {late.number}"]
    assert "was due on" in mail.outbox[-1].body and "€" not in mail.outbox[-1].subject
    assert emails.send_reminders() == []  # not again within 7 days
    Document.objects.filter(pk=late.pk).update(reminded_at=timezone.now() - timedelta(days=8))
    assert len(emails.send_reminders()) == 1
    mailer.save(CONFIG | {"overdue_days": 0})
    Document.objects.filter(pk=late.pk).update(reminded_at=None)
    assert emails.send_reminders() == []


def test_followup_digest():
    from modules.crm import daily as crm_daily
    from modules.crm import services as crm

    mailer.save(CONFIG)
    ravi = User.objects.create_user("ravi", email="ravi@asha.example")
    nobody = User.objects.create_user("noemail")
    crm.create_activity(kind="call", subject="Ring Acme", assigned_to=ravi, due_at=timezone.now())
    crm.create_activity(
        kind="call", subject="Later", assigned_to=ravi, due_at=timezone.now() + timedelta(days=3)
    )
    crm.create_activity(
        kind="call", subject="No address", assigned_to=nobody, due_at=timezone.now()
    )
    assert crm_daily.run() == ["Emailed ravi 1 follow-up(s)"]
    assert "Ring Acme" in mail.outbox[-1].body and "Later" not in mail.outbox[-1].body


def test_daily_runs_once_a_day(capsys):
    mailer.save(CONFIG)
    overdue_invoice(customer())
    assert len(daily.run()) == 1
    assert daily.run() is None
    call_command("daily")
    assert "Already done today." in capsys.readouterr().out
    call_command("daily", "--force")
    assert "Nothing to do." in capsys.readouterr().out  # reminded already: nothing new
    assert D("1")
