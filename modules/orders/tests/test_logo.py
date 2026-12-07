"""The business's logo (core.logo) on documents: on screen, in PDFs, in emails."""

import pytest
from django.core import mail

from contacts import services as contacts
from core import logo, mailer
from core.models import BusinessProfile, User
from core.modules import enable
from core.roles import Role, assign_role
from core.testing import logo_upload
from modules.orders import emails, pdf, services
from modules.orders.models import Kind

pytestmark = pytest.mark.django_db

LINES = [{"description": "Assam tea", "quantity": 2, "unit_price": "10"}]


@pytest.fixture(autouse=True)
def business():
    enable("contacts")
    enable("orders")
    profile = BusinessProfile.get()
    profile.name, profile.currency = "Asha Tea House", "EUR"
    profile.save()


@pytest.fixture
def documents():
    customer = contacts.create_contact(name="Acme", is_customer=True, email="buy@acme.example")
    supplier = contacts.create_contact(name="Leaf Co", is_vendor=True)
    return [
        services.create_document(kind, contact=customer if sale else supplier, lines=LINES)
        for kind, sale in (
            (Kind.QUOTE, True),
            (Kind.ORDER, True),
            (Kind.INVOICE, True),
            (Kind.PURCHASE_ORDER, False),
            (Kind.BILL, False),
        )
    ]


def has_image(data: bytes) -> bool:
    return b"/Subtype /Image" in data


def test_documents_show_the_logo_on_screen(client, documents):
    user = User.objects.create_user("staff")
    assign_role(user, Role.STAFF)
    client.force_login(user)
    for document in documents:
        page = client.get(f"/orders/{document.pk}/").content.decode()
        assert "doc-logo" not in page and 'class="avatar avatar-lg"' in page
    logo.save(logo_upload())
    for document in documents:
        page = client.get(f"/orders/{document.pk}/").content.decode()
        assert 'class="business-logo doc-logo"' in page, document.kind


def test_pdfs_have_the_logo_only_when_there_is_one(documents):
    for document in documents:
        assert not has_image(pdf.render(document))
    logo.save(logo_upload("JPEG", size=(1200, 200), mode="RGB"))
    for document in documents:
        assert has_image(pdf.render(document)), document.kind


def test_a_missing_logo_file_still_makes_a_pdf(documents):
    logo.save(logo_upload())
    profile = BusinessProfile.get()
    profile.logo.storage.delete(profile.logo.name)
    data = pdf.render(documents[0])
    assert data.startswith(b"%PDF") and not has_image(data)


def test_emailed_documents_carry_the_logo(documents):
    mailer.save({"host": "smtp.example.com", "from_email": "shop@example.com"})
    logo.save(logo_upload())
    quote = documents[0]
    emails.send_document(quote, to="buy@acme.example", subject="Quote", message="Hello")
    _name, content, kind = mail.outbox[-1].attachments[0]
    assert kind == "application/pdf" and has_image(content)
