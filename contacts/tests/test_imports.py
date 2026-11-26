import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from contacts.models import Contact
from core.models import User
from core.modules import enable
from core.roles import Role, assign_role

pytestmark = pytest.mark.django_db


def csv_file(text, name="data.csv"):
    return SimpleUploadedFile(name, text.encode("utf-8"), content_type="text/csv")


def signed_in(client, role=Role.OWNER):
    user = User.objects.create_user("owner")
    assign_role(user, role)
    client.force_login(user)


def test_import_contacts(client):
    enable("contacts")
    signed_in(client)
    upload = csv_file(
        "Name,Type,Company,Email,Customer,Country\n"
        "Acme Traders,company,,sales@acme.example,yes,us\n"
        "Ravi Kumar,,Acme Traders,ravi@acme.example,,\n"
    )
    response = client.post("/contacts/import/", {"file": upload})
    assert b"2 added" in response.content
    acme = Contact.objects.get(name="Acme Traders")
    assert (acme.kind, acme.is_customer, acme.country) == ("company", True, "US")
    ravi = Contact.objects.get(name="Ravi Kumar")
    assert (ravi.kind, ravi.company) == ("person", acme)
    again = client.post(
        "/contacts/import/", {"file": csv_file("name,email\nacme traders,x@y.example\n")}
    )
    assert b"1 updated" in again.content


def test_template_download_and_permission(client):
    enable("contacts")
    user = User.objects.create_user("staff")
    assign_role(user, Role.STAFF)
    client.force_login(user)
    response = client.get("/contacts/import/", {"template": "1"})
    assert response["Content-Disposition"] == 'attachment; filename="import-contacts-template.csv"'
    assert response.content.decode().startswith("name,kind,company,email")
    enable("inventory")
    assert client.get("/inventory/products/import/").status_code == 403
