import pytest
from django.test import override_settings

from core import setup
from core.models import AuditEntry, BusinessProfile, User
from core.modules import enabled_keys
from core.roles import Role, get_role

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("setup_on")]

PASSWORD = "correct-horse-battery-staple"
FORM = {
    "business_name": "Asha Tea House",
    "currency": "inr",
    "timezone": "Asia/Kolkata",
    "username": "Asha",
    "first_name": "Asha",
    "email": "",
    "password1": PASSWORD,
    "password2": PASSWORD,
}


@pytest.fixture
def setup_on():
    setup.forget()
    with override_settings(SUITE_REQUIRE_SETUP=True):
        yield
    setup.forget()


# --- before setup -----------------------------------------------------------


@pytest.mark.parametrize("path", ["/", "/accounts/login/", "/contacts/", "/settings/business/"])
def test_everything_redirects_to_setup(client, path):
    response = client.get(path)
    assert (response.status_code, response.url) == (302, "/setup/")


def test_setup_and_healthz_reachable(client):
    assert client.get("/setup/").status_code == 200
    assert client.get("/healthz").status_code == 200


def test_signed_in_non_owner_still_sent_to_setup(client):
    client.force_login(User.objects.create_user("ravi"))
    assert client.get("/").url == "/setup/"


# --- completing it ----------------------------------------------------------


def test_setup_creates_profile_owner_and_signs_in(client):
    response = client.post("/setup/", FORM)
    # First stop: the Security page, which shows the Owner's recovery key once.
    assert (response.status_code, response.url) == (302, "/settings/security/")

    profile = BusinessProfile.get()
    assert (profile.name, profile.currency, profile.timezone) == (
        "Asha Tea House",
        "INR",
        "Asia/Kolkata",
    )
    owner = User.objects.get(username="Asha")
    assert get_role(owner) == Role.OWNER
    assert owner.check_password(PASSWORD)
    assert enabled_keys() == {"contacts"}

    security = client.get("/settings/security/")
    assert b"Welcome, Asha. Asha Tea House is ready." in security.content
    assert b"Your recovery key" in security.content
    assert b"Your recovery key" not in client.get("/settings/security/").content  # once
    assert client.get("/").status_code == 200
    assert int(client.session["_auth_user_id"].replace("-", ""), 16) == owner.pk.int


def test_setup_is_audited(client):
    client.post("/setup/", FORM)
    log = {(e.action, e.object_type) for e in AuditEntry.objects.all()}
    assert {
        ("create", "core.businessprofile"),
        ("create", "core.user"),
        ("update", "core.user"),  # role: Owner
        ("create", "core.modulestate"),
        ("login", "core.user"),
    } <= log
    role = AuditEntry.objects.get(action="update", object_type="core.user")
    assert role.changes == {"role": [None, "Owner"]}
    assert "correct-horse" not in str(list(AuditEntry.objects.values("changes")))


def test_cannot_run_again(client):
    client.post("/setup/", FORM)
    client.logout()
    assert client.get("/setup/").status_code == 404
    response = client.post("/setup/", {**FORM, "username": "mallory"})
    assert response.status_code == 404
    assert not User.objects.filter(username="mallory").exists()
    assert client.get("/").url.startswith("/accounts/login/")  # normal sign-in from now on


def test_complete_after_a_restart(client):
    client.post("/setup/", FORM)
    setup.forget()  # as if the process restarted
    client.logout()
    assert client.get("/setup/").status_code == 404


# --- validation -------------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"business_name": ""}, "business_name"),
        ({"currency": "rupees"}, "currency"),
        ({"timezone": "Mars/Base"}, "timezone"),
        ({"username": ""}, "username"),
        ({"username": "has space"}, "username"),
        ({"password2": "something-else-entirely"}, "password2"),
        ({"password1": "12345678", "password2": "12345678"}, "password1"),
        ({"password1": "asha", "password2": "asha"}, "password1"),
    ],
)
def test_bad_input_shows_errors_and_saves_nothing(client, changes, field):
    response = client.post("/setup/", {**FORM, **changes})
    assert response.status_code == 200
    assert field in response.context["form"].errors
    assert not User.objects.exists()
    assert not setup.is_complete()


def test_username_taken_case_insensitively(client):
    User.objects.create_user("asha")  # exists, but isn't an Owner
    response = client.post("/setup/", FORM)
    assert "username" in response.context["form"].errors


# --- an Owner already exists (e.g. made with createsuperuser) ---------------


def test_existing_owner_only_names_the_business(client):
    User.objects.create_superuser("root", password=PASSWORD)
    page = client.get("/setup/")
    assert "username" not in page.context["form"].fields
    response = client.post(
        "/setup/", {k: FORM[k] for k in ("business_name", "currency", "timezone")}
    )
    assert response.url == "/accounts/login/"
    assert User.objects.count() == 1
    assert setup.is_complete()


def test_existing_profile_is_prefilled(client):
    BusinessProfile.objects.create(name="Old name", currency="EUR", timezone="Europe/Paris")
    form = client.get("/setup/").context["form"]
    assert (form["business_name"].value(), form["currency"].value(), form["timezone"].value()) == (
        "Old name",
        "EUR",
        "Europe/Paris",
    )


def test_profile_created_once_with_real_values(client):
    client.post("/setup/", FORM)
    entries = AuditEntry.objects.filter(object_type="core.businessprofile")
    [entry] = entries
    assert entry.action == "create"
    assert entry.changes["name"] == [None, "Asha Tea House"]


def test_second_wizard_loses_cleanly(client):
    from core.views import _complete_setup

    data = {
        **FORM,
        "currency": "INR",
        "password1": PASSWORD,
    }
    assert _complete_setup(data, with_account=True)[0] is True
    again = {**data, "username": "mallory"}
    assert _complete_setup(again, with_account=True) == (False, None)
    assert not User.objects.filter(username="mallory").exists()


def test_setup_shows_where_data_is_kept(client, settings, tmp_path):
    settings.DATA_DIR = tmp_path
    with override_settings(SUITE_REQUIRE_SETUP=True):
        setup.forget()
        response = client.get("/setup/")
    assert str(tmp_path).encode() in response.content
