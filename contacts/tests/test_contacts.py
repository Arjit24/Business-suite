import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.urls import reverse

from contacts import services
from contacts.models import Contact
from core.models import AuditEntry, User
from core.modules import enable
from core.roles import Role, assign_role

pytestmark = pytest.mark.django_db

PERSON, COMPANY = Contact.Kind.PERSON, Contact.Kind.COMPANY


@pytest.fixture(autouse=True)
def contacts_on():
    enable("contacts")


@pytest.fixture
def acme():
    return services.create_contact(kind=COMPANY, name="Acme Traders", is_customer=True)


@pytest.fixture
def ravi(acme):
    return services.create_contact(
        name="Ravi Kumar", email="ravi@example.com", phone="555 0101", company=acme, is_lead=True
    )


def signed_in(client, role):
    user = User.objects.create_user(f"user-{role.name.lower() if role else 'none'}")
    assign_role(user, role)
    client.force_login(user)
    return user


# --- model rules ------------------------------------------------------------


def test_company_cannot_belong_to_a_company(acme):
    other = Contact(kind=COMPANY, name="Sub Ltd", company=acme)
    with pytest.raises(ValidationError) as info:
        other.full_clean()
    assert "company" in info.value.message_dict


def test_database_also_refuses_company_in_company(acme):
    with pytest.raises(IntegrityError), transaction.atomic():
        Contact.objects.create(kind=COMPANY, name="Sub Ltd", company=acme)


def test_person_cannot_belong_to_a_person(ravi):
    with pytest.raises(ValidationError, match="not a person"):
        Contact(name="Asha", company=ravi).full_clean()


def test_company_with_people_cannot_become_a_person(acme, ravi):
    acme.kind = PERSON
    with pytest.raises(ValidationError) as info:
        acme.full_clean()
    assert "kind" in info.value.message_dict


def test_roles_property(ravi, acme):
    assert ravi.roles == ["Lead"]
    assert acme.roles == ["Customer"]


def test_company_delete_is_protected_outside_the_service(acme, ravi):
    with pytest.raises(ProtectedError):
        acme.delete()


# --- services ---------------------------------------------------------------


def test_create_validates():
    with pytest.raises(ValidationError):
        services.create_contact(name="", email="not-an-email")
    assert Contact.objects.count() == 0


def test_search_matches_name_email_and_phone(acme, ravi):
    assert list(services.search_contacts("kumar")) == [ravi]
    assert list(services.search_contacts("RAVI@EXAMPLE")) == [ravi]
    assert list(services.search_contacts("0101")) == [ravi]
    assert set(services.search_contacts("")) == {acme, ravi}


def test_search_filters_by_kind_and_role(acme, ravi):
    assert list(services.search_contacts(kind=COMPANY)) == [acme]
    assert list(services.search_contacts(role="lead")) == [ravi]
    assert list(services.customers()) == [acme]
    assert list(services.vendors()) == []
    assert set(services.search_contacts(kind="bogus", role="bogus")) == {acme, ravi}


def test_update_and_get(ravi):
    services.update_contact(ravi, phone="555 9999")
    assert services.get_contact(ravi.pk).phone == "555 9999"
    with pytest.raises(ValidationError):
        services.update_contact(ravi, email="nope")


def test_get_missing_returns_none():
    assert services.get_contact("00000000-0000-0000-0000-000000000000") is None


def test_delete_company_keeps_its_people(acme, ravi):
    services.delete_contact(acme)
    ravi.refresh_from_db()
    assert ravi.company is None
    assert not Contact.objects.filter(pk=acme.pk).exists()


# --- audit ------------------------------------------------------------------


def test_changes_are_audited(acme, ravi):
    acme_id = str(acme.pk)  # Django clears pk on delete
    services.update_contact(ravi, phone="555 9999")
    services.delete_contact(acme)
    entries = AuditEntry.objects.filter(object_type="contacts.contact").order_by("created_at")
    log = [(e.action, e.object_label, sorted(e.changes)) for e in entries]
    assert [row[:2] for row in log] == [
        ("create", "Acme Traders"),
        ("create", "Ravi Kumar"),
        ("update", "Ravi Kumar"),
        ("update", "Ravi Kumar"),  # detached from Acme before the delete
        ("delete", "Acme Traders"),
    ]
    create_ravi, phone, detach, delete = (e.changes for e in entries[1:])
    assert create_ravi["company"] == [None, acme_id]
    assert phone == {"phone": ["555 0101", "555 9999"]}
    assert detach == {"company": [acme_id, None]}
    assert delete["name"] == ["Acme Traders", None]


# --- views: permissions -----------------------------------------------------


def url(name, *args):
    return reverse(f"contacts:{name}", args=args)


@pytest.mark.parametrize(
    ("role", "view", "manage", "delete"),
    [
        (None, 403, 403, 403),
        (Role.STAFF, 200, 200, 403),
        (Role.MANAGER, 200, 200, 200),
        (Role.OWNER, 200, 200, 200),
    ],
)
def test_permissions_by_role(client, ravi, role, view, manage, delete):
    signed_in(client, role)
    assert client.get(url("index")).status_code == view
    assert client.get(url("detail", ravi.pk)).status_code == view
    assert client.get(url("create")).status_code == manage
    assert client.get(url("edit", ravi.pk)).status_code == manage
    assert client.get(url("delete", ravi.pk)).status_code == delete


def test_staff_cannot_delete_by_post(client, ravi):
    signed_in(client, Role.STAFF)
    assert client.post(url("delete", ravi.pk)).status_code == 403
    assert Contact.objects.filter(pk=ravi.pk).exists()


def test_switched_off_means_404(client, ravi):
    from core.modules import disable

    signed_in(client, Role.OWNER)
    disable("contacts")
    assert client.get(url("index")).status_code == 404


# --- views: list and search -------------------------------------------------


def listed(response):
    """Names shown as result rows (each row's name is a link)."""
    return {c.name for c in response.context["page"].object_list}


def test_list_and_search(client, acme, ravi):
    signed_in(client, Role.STAFF)
    response = client.get(url("index"))
    assert listed(response) == {"Acme Traders", "Ravi Kumar"}
    assert b">Ravi Kumar</a>" in response.content
    assert listed(client.get(url("index"), {"q": "ravi"})) == {"Ravi Kumar"}
    assert listed(client.get(url("index"), {"kind": "company"})) == {"Acme Traders"}
    assert listed(client.get(url("index"), {"role": "customer"})) == {"Acme Traders"}


def test_htmx_request_gets_only_the_results(client, ravi):
    signed_in(client, Role.STAFF)
    response = client.get(url("index"), {"q": "ravi"}, headers={"HX-Request": "true"})
    body = response.content.decode()
    assert "Ravi Kumar" in body
    assert "<html" not in body and "<form" not in body


def test_list_is_paged(client):
    signed_in(client, Role.STAFF)
    Contact.objects.bulk_create(Contact(name=f"Contact {i:03}") for i in range(55))
    first = client.get(url("index")).content.decode()
    assert "Contact 049" in first and "Contact 050" not in first and "Page 1 of 2" in first
    second = client.get(url("index"), {"page": 2}).content.decode()
    assert "Contact 054" in second


# --- views: create, edit, delete --------------------------------------------


def test_create_via_form(client, acme):
    signed_in(client, Role.STAFF)
    response = client.post(
        url("create"), {"kind": "person", "name": "Asha Rao", "company": acme.pk, "country": "in"}
    )
    asha = Contact.objects.get(name="Asha Rao")
    assert response.url == url("detail", asha.pk)
    assert (asha.company, asha.country) == (acme, "IN")
    entry = AuditEntry.objects.get(object_id=str(asha.pk))
    assert (entry.action, entry.actor_label) == ("create", "user-staff")


def test_form_offers_only_companies(client, acme, ravi):
    signed_in(client, Role.STAFF)
    form = client.get(url("edit", acme.pk)).context["form"]
    assert list(form.fields["company"].queryset) == []  # not itself, not people
    form = client.get(url("edit", ravi.pk)).context["form"]
    assert list(form.fields["company"].queryset) == [acme]


def test_edit_via_form_shows_errors(client, acme):
    signed_in(client, Role.STAFF)
    response = client.post(url("edit", acme.pk), {"kind": "company", "name": ""})
    assert response.status_code == 200
    assert "name" in response.context["form"].errors
    acme.refresh_from_db()
    assert acme.name == "Acme Traders"


def test_delete_via_form(client, acme, ravi):
    signed_in(client, Role.MANAGER)
    assert b"1 person is linked" in client.get(url("delete", acme.pk)).content
    response = client.post(url("delete", acme.pk))
    assert response.url == url("index")
    assert not Contact.objects.filter(pk=acme.pk).exists()
    ravi.refresh_from_db()
    assert ravi.company is None
