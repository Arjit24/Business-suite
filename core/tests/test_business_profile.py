import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse

from core.models import AuditEntry, BusinessProfile, User
from core.roles import Role, assign_role

pytestmark = pytest.mark.django_db

URL = reverse("business_profile")

VALID = {
    "name": "Ravi's Bakery",
    "legal_name": "",
    "email": "hello@example.com",
    "phone": "+81 3 1234 5678",
    "address_line1": "1-2-3 Example Street",
    "address_line2": "",
    "city": "Osaka",
    "region": "",
    "postal_code": "530-0001",
    "country": "jp",
    "currency": "jpy",
    "timezone": "Asia/Tokyo",
    "locale": "ja-JP",
}


def user_with(role):
    user = User.objects.create_user(f"user-{role.name.lower() if role else 'none'}")
    assign_role(user, role)
    return user


# --- one row ----------------------------------------------------------------


def test_get_creates_the_row_once():
    first = BusinessProfile.get()
    second = BusinessProfile.get()
    assert first.pk == second.pk
    assert BusinessProfile.objects.count() == 1
    assert (first.timezone, first.locale) == ("UTC", "en")


def test_second_row_rejected_by_the_database():
    BusinessProfile.get()
    with pytest.raises(IntegrityError), transaction.atomic():
        BusinessProfile.objects.create(name="Another business")
    assert BusinessProfile.objects.count() == 1


def test_singleton_flag_cannot_be_set_false():
    profile = BusinessProfile.get()
    profile.singleton = False
    with pytest.raises(IntegrityError), transaction.atomic():
        profile.save()


# --- validation -------------------------------------------------------------


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("currency", "EURO"),
        ("currency", "eu1"),
        ("country", "DEU"),
        ("timezone", "Mars/Olympus_Mons"),
        ("locale", "english"),
    ],
)
def test_bad_values_rejected(field, value):
    profile = BusinessProfile(name="Shop", currency="EUR")
    setattr(profile, field, value)
    with pytest.raises(ValidationError) as info:
        profile.full_clean()
    assert field in info.value.message_dict


@pytest.mark.parametrize("locale", ["en", "en-GB", "pt-BR", "zh-Hant-TW", "es-419"])
def test_locales_accepted(locale):
    BusinessProfile(name="Shop", currency="EUR", locale=locale).full_clean()


# --- who can edit -----------------------------------------------------------


def test_signed_out_users_go_to_login(client):
    response = client.get(URL)
    assert response.status_code == 302
    assert response.url.startswith(reverse("login"))


@pytest.mark.parametrize("role", [None, Role.STAFF])
def test_staff_get_403(client, role):
    client.force_login(user_with(role))
    assert client.get(URL).status_code == 403
    assert client.post(URL, VALID).status_code == 403
    assert BusinessProfile.objects.filter(name=VALID["name"]).count() == 0


def test_managers_see_only_the_logo(client):
    """Managers change the logo (core.logo), never the business's details."""
    client.force_login(user_with(Role.MANAGER))
    response = client.get(URL)
    assert response.status_code == 200
    assert response.context["form"] is None
    assert b"Only an Owner can change" in response.content
    assert client.post(URL, {**VALID, "action": "profile"}).status_code == 403
    assert BusinessProfile.objects.filter(name=VALID["name"]).count() == 0


def test_owner_can_edit(client):
    client.force_login(user_with(Role.OWNER))
    assert client.get(URL).status_code == 200
    response = client.post(URL, VALID, follow=True)
    assert response.redirect_chain == [(URL, 302)]
    assert b"Business profile saved." in response.content
    profile = BusinessProfile.get()
    assert (profile.name, profile.city, profile.timezone) == (
        "Ravi's Bakery",
        "Osaka",
        "Asia/Tokyo",
    )
    assert (profile.currency, profile.country) == ("JPY", "JP")  # normalised to capitals


def test_owner_sees_errors_and_nothing_saves(client):
    client.force_login(user_with(Role.OWNER))
    response = client.post(URL, {**VALID, "name": "", "currency": "", "timezone": "Nowhere"})
    assert response.status_code == 200
    errors = response.context["form"].errors
    assert {"name", "currency", "timezone"} <= errors.keys()
    assert BusinessProfile.get().name == ""


# --- audited ----------------------------------------------------------------


def test_edits_are_audited(client):
    owner = user_with(Role.OWNER)
    client.force_login(owner)
    client.post(URL, VALID)
    client.post(URL, {**VALID, "phone": "+81 6 0000 0000"})

    profile = BusinessProfile.get()
    entries = AuditEntry.objects.filter(
        object_type="core.businessprofile", object_id=str(profile.pk)
    )
    actions = sorted(entries.values_list("action", flat=True))
    assert actions == ["create", "update", "update"]

    last = entries.order_by("-created_at").first()
    assert last.changes == {"phone": ["+81 3 1234 5678", "+81 6 0000 0000"]}
    assert (last.actor_id, last.object_label) == (owner.pk, "Ravi's Bakery")
    assert all("singleton" not in e.changes for e in entries)
