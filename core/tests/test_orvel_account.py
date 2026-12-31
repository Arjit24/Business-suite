"""Orvel accounts on this computer (core.orvel_account), against the fake
server in core.testing, with frozen time."""

from datetime import UTC, datetime, timedelta

import pytest
from django.test import override_settings
from django.urls import reverse

from core import account_tokens, orvel_account
from core.models import BusinessProfile, User
from core.roles import Role, assign_role, get_role
from core.testing import FakeAccountsServer, frozen

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
PASSWORD = "a long enough password 42"


@pytest.fixture
def server(tmp_path):
    fake = FakeAccountsServer()
    with fake.installed(tmp_path):
        yield fake


@pytest.fixture
def business(server, db):
    bid = server.add_business()
    profile = BusinessProfile.get()
    profile.name = "Leaf & Co"
    profile.currency = "EUR"
    profile.orvel_business_id = bid
    profile.save()
    return bid


def make_user(username="asha", role=Role.STAFF):
    user = User.objects.create_user(username, password=PASSWORD)
    assign_role(user, role)
    return user


def sign_in(client, user, password=PASSWORD):
    return client.post(reverse("login"), {"username": user.username, "password": password})


@pytest.fixture
def now():
    moment = [T0]
    with frozen(moment):
        yield moment


@pytest.fixture
def enrolled(client, server, business, now):
    """A Staff member signed in and enrolled on this computer at T0."""
    user = make_user()
    number = server.add_member(business, "staff")
    sign_in(client, user)
    response = client.post(reverse("account_member"), {"member_number": number})
    assert response.status_code == 302 and response.url == reverse("home")
    user.number = number
    return user


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("m7qk-4m2x-9trd-e61h-pz0w", "M7QK4M2X9TRDE61HPZ0W"),
        (" M7QK 4M2X 9TRD E6IH PZOW ", "M7QK4M2X9TRDE61HPZ0W"),
    ],
)
def test_numbers_are_forgiving(typed, expected):
    assert orvel_account.normalize_number(typed) == expected


@pytest.mark.parametrize(
    "typed",
    ["", "M123", "B7QK4M2X9TRDE61HPZ0W", "M7QK4M2X9TRDE61HPZ0U", "M7QK4M2X9TRDE61HPZ0W2"],
)
def test_numbers_that_cant_be(typed):
    with pytest.raises(orvel_account.AccountError):
        orvel_account.normalize_number(typed)


# --- local-only -----------------------------------------------------------------------


@pytest.mark.django_db
def test_local_only_by_default(client, settings):
    assert settings.SUITE_ACCOUNTS_URL == ""
    assert not orvel_account.is_on()
    user = make_user()
    response = sign_in(client, user)
    assert response.status_code == 302 and response.url == reverse("home")
    assert client.get(reverse("home")).status_code == 200
    assert client.post(reverse("account_check")).status_code == 404
    assert not orvel_account.folder().joinpath("people").exists()


@pytest.mark.django_db
def test_off_without_a_trusted_key(tmp_path, monkeypatch):
    monkeypatch.setattr(account_tokens, "bundled_dir", lambda: tmp_path / "no-keys")
    with override_settings(
        SUITE_ACCOUNTS_URL="https://accounts.test",
        SUITE_ACCOUNTS_KEYS=str(tmp_path),
        SUITE_ACCOUNTS_DIR=str(tmp_path / "state"),
    ):
        assert not orvel_account.is_on()


@pytest.mark.django_db
def test_unlinked_business_works_as_before(client, server):
    BusinessProfile.objects.update_or_create(singleton=True, defaults={"name": "Leaf"})
    user = make_user()
    sign_in(client, user)
    assert client.get(reverse("home")).status_code == 200


# --- enrolment ------------------------------------------------------------------------


@pytest.mark.django_db
def test_first_sign_in_asks_for_the_member_number(client, server, business, now):
    user = make_user()
    number = server.add_member(business, "staff")
    response = sign_in(client, user)
    assert client.get(reverse("home")).url == reverse("account_member")
    page = client.get(reverse("account_member"))
    assert b"Member number" in page.content and b'name="password"' not in page.content

    wrong = client.post(reverse("account_member"), {"member_number": server.add_business()})
    assert b"look like an Orvel number" in wrong.content
    unknown = client.post(reverse("account_member"), {"member_number": "M" + "2" * 19})
    assert b"doesn&#x27;t know that member number" in unknown.content

    response = client.post(reverse("account_member"), {"member_number": number.lower()})
    assert response.url == reverse("home")
    assert client.get(reverse("home")).status_code == 200
    state = orvel_account.device_state(user.pk)
    assert state["device_id"] in server.devices and number not in str(state)
    assert "lock" in state and "private" not in state


@pytest.mark.django_db
def test_member_number_of_another_business_is_refused(client, server, business, now):
    user = make_user()
    sign_in(client, user)
    other = server.add_member(server.add_business(), "staff")
    response = client.post(reverse("account_member"), {"member_number": other})
    assert b"belongs to another business" in response.content
    assert orvel_account.status(user).kind == orvel_account.NEEDS_MEMBER


@pytest.mark.django_db
def test_revoked_member_number_cant_enrol(client, server, business, now):
    user = make_user()
    number = server.add_member(business, "staff")
    server.revoke(number)
    sign_in(client, user)
    response = client.post(reverse("account_member"), {"member_number": number})
    assert b"switched off" in response.content


@pytest.mark.django_db
def test_enrolment_after_a_restart_asks_for_the_password(client, server, business, now):
    user = make_user()
    number = server.add_member(business, "staff")
    sign_in(client, user)
    orvel_account.forget_all()  # the app restarted; the session lives on
    page = client.get(reverse("account_member"))
    assert b'name="password"' in page.content
    bad = client.post(reverse("account_member"), {"member_number": number, "password": "nope"})
    assert b"password isn" in bad.content
    good = client.post(reverse("account_member"), {"member_number": number, "password": PASSWORD})
    assert good.url == reverse("home")
    orvel_account.forget_all()
    client.post(reverse("logout"))
    sign_in(client, user)  # the key made with the password opens again
    assert orvel_account.key_is_open(user)


@pytest.mark.django_db
def test_offline_at_enrolment(client, server, business, now):
    user = make_user()
    number = server.add_member(business, "staff")
    sign_in(client, user)
    server.down = True
    response = client.post(reverse("account_member"), {"member_number": number})
    assert b"reach Orvel" in response.content


# --- the offline table -------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("after", "kind", "days"),
    [
        (timedelta(hours=1), orvel_account.OK, 0),
        (timedelta(days=1, hours=23), orvel_account.OK, 1),
        (timedelta(days=2), orvel_account.WARN, 2),
        (timedelta(days=9), orvel_account.WARN, 9),
        (timedelta(days=13, hours=23), orvel_account.WARN, 13),
        (timedelta(days=14), orvel_account.READ_ONLY, 14),
        (timedelta(days=40), orvel_account.READ_ONLY, 40),
    ],
)
def test_status_by_age(enrolled, now, after, kind, days):
    now[0] = T0 + after
    found = orvel_account.status(enrolled)
    assert (found.kind, found.days) == (kind, days)


@pytest.mark.django_db
def test_under_two_days_shows_nothing(client, enrolled, now):
    now[0] = T0 + timedelta(days=1)
    page = client.get(reverse("home"))
    assert b"account-banner" not in page.content


@pytest.mark.django_db
def test_two_to_fourteen_days_shows_a_banner(client, enrolled, now):
    now[0] = T0 + timedelta(days=5)
    page = client.get(reverse("home")).content.decode()
    assert "account-banner" in page
    assert "hasn't checked your account for 5 days" in page
    assert "after 15 December" in page
    assert "Check now" in page
    # Still saving normally.
    response = client.post(reverse("security"), {"action": "nothing"})
    assert response.status_code != 409


@pytest.mark.django_db
def test_over_fourteen_days_is_read_only(client, enrolled, now):
    now[0] = T0 + timedelta(days=14, minutes=1)
    page = client.get(reverse("home"))
    assert page.status_code == 200 and b"read-only" in page.content
    refused = client.post(reverse("business_profile"), {"name": "Changed"})
    assert refused.status_code == 409
    assert b"Nothing was saved" in refused.content and b"Go back" in refused.content
    assert BusinessProfile.get().name == "Leaf & Co"
    htmx = client.post(reverse("business_profile"), {"name": "x"}, HTTP_HX_REQUEST="true")
    assert htmx.status_code == 409 and htmx["HX-Reswap"] == "none"
    # Signing out and checking are still allowed.
    assert client.post(reverse("account_check")).status_code == 302
    assert client.post(reverse("logout")).status_code == 302


@pytest.mark.django_db
def test_read_only_starts_with_the_next_request(client, enrolled, now):
    now[0] = T0 + timedelta(days=13, hours=23, minutes=59)
    assert client.get(reverse("security")).status_code == 200
    now[0] = T0 + timedelta(days=14, minutes=1)
    # The session is still open: pages show, the save is refused with a message.
    assert client.get(reverse("security")).status_code == 200
    assert client.post(reverse("security"), {"action": "x"}).status_code == 409


@pytest.mark.django_db
def test_check_now_ends_read_only(client, enrolled, now):
    now[0] = T0 + timedelta(days=20)
    response = client.post(reverse("account_check"), {"next": reverse("home")})
    assert response.url == reverse("home")
    assert orvel_account.status(enrolled).kind == orvel_account.OK
    assert b"account-banner" not in client.get(reverse("home")).content


@pytest.mark.django_db
def test_check_now_offline_keeps_read_only(client, server, enrolled, now):
    now[0] = T0 + timedelta(days=20)
    server.down = True
    client.post(reverse("account_check"))
    assert orvel_account.status(enrolled).read_only


@pytest.mark.django_db
def test_check_now_after_a_restart_takes_the_password(client, enrolled, now):
    now[0] = T0 + timedelta(days=20)
    orvel_account.forget_all()
    page = client.get(reverse("home")).content.decode()
    assert 'name="password"' in page
    client.post(reverse("account_check"), {"password": "wrong"})
    assert orvel_account.status(enrolled).read_only
    client.post(reverse("account_check"), {"password": PASSWORD})
    assert orvel_account.status(enrolled).kind == orvel_account.OK


@pytest.mark.django_db
def test_server_down_never_stops_anyone_early(server, enrolled, now):
    server.down = True
    now[0] = T0 + timedelta(days=10)
    assert orvel_account.refresh_due() == [
        f"{enrolled.pk}: Can't reach Orvel right now. Check the internet connection."
    ]
    assert orvel_account.status(enrolled).kind == orvel_account.WARN


# --- the clock ------------------------------------------------------------------------------


@pytest.mark.django_db
def test_clock_going_backwards_counts_as_expired(client, server, enrolled, now):
    now[0] = T0 + timedelta(days=1)
    client.get(reverse("home"))  # seen on this computer
    now[0] = T0 + timedelta(hours=12)  # the clock was turned back
    found = orvel_account.status(enrolled)
    assert found.read_only and found.reason == "clock"
    assert b"clock is earlier" in client.get(reverse("home")).content
    # A few minutes back is drift, not a change.
    now[0] = T0 + timedelta(days=1) - timedelta(minutes=3)
    assert orvel_account.status(enrolled).kind == orvel_account.OK
    # Until the next sync.
    now[0] = T0 + timedelta(hours=12)
    orvel_account.refresh(enrolled.pk)
    assert orvel_account.status(enrolled).kind == orvel_account.OK


@pytest.mark.django_db
def test_a_tampered_token_is_read_only(enrolled, now):
    state = orvel_account.device_state(enrolled.pk)
    state["token"] = state["token"][:-4] + "AAAA"
    orvel_account._save_state(enrolled.pk, state)
    found = orvel_account.status(enrolled)
    assert found.read_only and found.reason == "bad_token"


# --- refreshing -------------------------------------------------------------------------------


@pytest.mark.django_db
def test_refresh_every_four_hours(server, enrolled, now):
    calls = len(server.calls)
    now[0] = T0 + timedelta(hours=3)
    assert orvel_account.refresh_due() == []
    now[0] = T0 + timedelta(hours=4)
    assert orvel_account.refresh_due() == [f"{enrolled.pk}: synced"]
    assert ("POST", "/v1/tokens") in server.calls[calls:]
    token = account_tokens.verify(
        orvel_account.device_state(enrolled.pk)["token"], orvel_account.trusted_keys()
    )
    assert token.issued_at == T0 + timedelta(hours=4)


@pytest.mark.django_db
def test_sign_in_asks_for_a_refresh(client, server, enrolled, now):
    now[0] = T0 + timedelta(hours=1)
    client.post(reverse("logout"))
    sign_in(client, enrolled)
    assert orvel_account.refresh_due() == [f"{enrolled.pk}: synced"]
    assert orvel_account.refresh_due() == []  # once


@pytest.mark.django_db
def test_idle_people_are_not_refreshed(server, enrolled, now, settings):
    settings.SESSION_COOKIE_AGE = 0
    now[0] = T0 + timedelta(hours=5)
    assert orvel_account.refresh_due() == []
    assert not orvel_account.key_is_open(enrolled)


@pytest.mark.django_db
def test_role_changes_follow_the_server(server, enrolled, now):
    server.set_role(enrolled.number, "manager")
    orvel_account.refresh(enrolled.pk)
    enrolled.refresh_from_db()
    assert get_role(enrolled) == Role.MANAGER


@pytest.mark.django_db
def test_the_last_owner_is_never_demoted_locally(client, server, business, now):
    owner = make_user("olu", Role.OWNER)
    number = server.add_member(business, "owner")
    sign_in(client, owner)
    client.post(reverse("account_member"), {"member_number": number})
    server.set_role(number, "staff")
    orvel_account.refresh(owner.pk)
    assert get_role(owner) == Role.OWNER


@pytest.mark.django_db
@pytest.mark.database_owner  # outside team mode the app writes as the database owner
def test_enrolment_applies_the_role(client, server, business, now):
    user = make_user()
    number = server.add_member(business, "manager")
    sign_in(client, user)
    client.post(reverse("account_member"), {"member_number": number})
    assert get_role(user) == Role.MANAGER


@pytest.mark.django_db
def test_new_server_key_is_learned(server, enrolled, now):
    new = server.rotate()
    now[0] = T0 + timedelta(hours=5)
    orvel_account.refresh(enrolled.pk)
    assert new in orvel_account.trusted_keys()
    assert orvel_account.status(enrolled).kind == orvel_account.OK


# --- revocation -----------------------------------------------------------------------------


@pytest.mark.django_db
def test_revoked_signs_out_and_switches_off(client, server, enrolled, now):
    server.revoke(enrolled.number)
    now[0] = T0 + timedelta(hours=5)
    assert orvel_account.refresh_due() == [f"{enrolled.pk}: revoked"]
    enrolled.refresh_from_db()
    assert not enrolled.is_active
    assert not orvel_account.key_is_open(enrolled)
    state = orvel_account.device_state(enrolled.pk)
    assert state["revoked"] and "lock" not in state and "token" not in state
    # Signed out on the next request (Django drops an inactive user's session).
    response = client.get(reverse("home"))
    assert response.status_code == 302 and reverse("login") in response.url


@pytest.mark.django_db
def test_revoked_while_signed_in_signs_out(client, server, enrolled, now):
    # Revoked on this computer, account still active (team mode keeps it so).
    orvel_account._save_state(enrolled.pk, {"revoked": True})
    response = client.get(reverse("home"))
    assert response.url == reverse("login")
    assert "_auth_user_id" not in client.session


@pytest.mark.django_db
@pytest.mark.database_owner  # outside team mode the app writes as the database owner
def test_check_now_when_revoked(client, server, enrolled, now):
    server.revoke(enrolled.number)
    response = client.post(reverse("account_check"))
    assert response.url == reverse("login")


@pytest.mark.django_db
def test_removed_device_counts_as_revoked(server, enrolled, now):
    server.devices.clear()
    with pytest.raises(orvel_account.Revoked):
        orvel_account.refresh(enrolled.pk)


# --- passwords --------------------------------------------------------------------------------


@pytest.mark.django_db
def test_changing_your_password_keeps_the_device(
    client, server, enrolled, now, django_capture_on_commit_callbacks
):
    from core import accounts

    device = orvel_account.device_state(enrolled.pk)["device_id"]
    new = "another long password 77"
    with django_capture_on_commit_callbacks(execute=True):
        accounts.set_password(enrolled, new, by=enrolled)
    orvel_account.forget_all()
    client.post(reverse("logout"))
    sign_in(client, enrolled, new)
    assert orvel_account.key_is_open(enrolled)
    assert orvel_account.device_state(enrolled.pk)["device_id"] == device


@pytest.mark.django_db
def test_a_reset_by_someone_else_means_enrolling_again(
    client, server, enrolled, now, django_capture_on_commit_callbacks
):
    from core import accounts

    owner = make_user("olu", Role.OWNER)
    orvel_account.forget_all()  # the reset happens on another computer's request
    with django_capture_on_commit_callbacks(execute=True):
        temporary = accounts.reset_to_temporary(enrolled, by=owner)
    assert orvel_account.device_state(enrolled.pk) == {}
    client.post(reverse("logout"))
    sign_in(client, enrolled, temporary)
    assert orvel_account.status(enrolled).kind == orvel_account.NEEDS_MEMBER


# --- setup ----------------------------------------------------------------------------------------


def setup_data(**more):
    return {
        "business_name": "Leaf & Co",
        "currency": "EUR",
        "timezone": "UTC",
        "username": "olu",
        "password1": PASSWORD,
        "password2": PASSWORD,
        **more,
    }


@pytest.fixture
def fresh_setup():
    from core import setup

    setup.forget()
    with override_settings(SUITE_REQUIRE_SETUP=True):
        yield
    setup.forget()


@pytest.mark.django_db
def test_setup_links_the_business(client, server, now, fresh_setup):
    bid = server.add_business()
    number = server.add_member(bid, "owner")
    page = client.get(reverse("setup")).content.decode()
    assert "Orvel account (optional)" in page and "https://accounts.test/new" in page
    response = client.post(reverse("setup"), setup_data(member_number=number))
    assert response.status_code == 302
    owner = User.objects.get(username="olu")
    assert BusinessProfile.get().orvel_business_id == bid
    assert orvel_account.status(owner).kind == orvel_account.OK
    assert orvel_account.key_is_open(owner)
    assert client.get(reverse("home")).status_code == 200


@pytest.mark.django_db
def test_setup_needs_an_owners_number(client, server, now, fresh_setup):
    bid = server.add_business()
    response = client.post(
        reverse("setup"), setup_data(member_number=server.add_member(bid, "staff"))
    )
    assert b"not an Owner" in response.content
    assert not User.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize("number", ["12345", "M" + "2" * 19])
def test_setup_refuses_a_bad_number(client, server, now, fresh_setup, number):
    response = client.post(reverse("setup"), setup_data(member_number=number))
    assert response.status_code == 200 and not User.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize("number", ["", "   "])
def test_setup_without_a_number_is_local_only(client, server, now, fresh_setup, number):
    server.down = True  # any call to the server would fail
    response = client.post(reverse("setup"), setup_data(member_number=number))
    assert response.status_code == 302
    owner = User.objects.get(username="olu")
    assert BusinessProfile.get().orvel_business_id == ""
    assert orvel_account.status(owner).kind == orvel_account.OFF
    for name in ("home", "users", "user_add"):
        assert client.get(reverse(name)).status_code == 200
    assert "Orvel number" not in client.get(reverse("users")).content.decode()
    for name in ("orvel_business_number", "orvel_website_password"):
        assert client.get(reverse(name)).status_code == 404
    assert client.get(reverse("account_member")).status_code == 302
    added = client.post(reverse("user_add"), {"username": "sam", "role": "staff"})
    assert added.status_code == 200
    assert User.objects.filter(username="sam").exists()
    assert not orvel_account.folder().joinpath("people").exists()


@pytest.mark.django_db
def test_setup_offline_saves_nothing(client, server, now, fresh_setup):
    number = server.add_member(server.add_business(), "owner")
    server.down = True
    response = client.post(reverse("setup"), setup_data(member_number=number))
    assert b"reach Orvel" in response.content
    assert not User.objects.exists()


@pytest.mark.django_db
def test_local_only_setup_has_no_account_step(client, fresh_setup):
    page = client.get(reverse("setup")).content.decode()
    assert "Orvel account" not in page
    response = client.post(reverse("setup"), setup_data())
    assert response.status_code == 302
    assert BusinessProfile.get().orvel_business_id == ""


@pytest.mark.django_db
def test_team_mode_leaves_roles_and_accounts_to_the_owner(server, enrolled, now, monkeypatch):
    from core import team

    monkeypatch.setattr(team, "is_on", lambda: True)
    server.set_role(enrolled.number, "manager")
    orvel_account.refresh(enrolled.pk)
    assert get_role(enrolled) == Role.STAFF
    server.revoke(enrolled.number)
    with pytest.raises(orvel_account.Revoked):
        orvel_account.refresh(enrolled.pk)
    enrolled.refresh_from_db()
    assert enrolled.is_active  # switched off here; the database login is step 4's
    assert orvel_account.status(enrolled).kind == orvel_account.REVOKED
