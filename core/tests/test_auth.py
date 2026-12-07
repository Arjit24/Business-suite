from datetime import timedelta

import pytest
from django.conf import settings
from django.contrib.sessions.models import Session
from django.test import RequestFactory, override_settings
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from core.auth import lockout_username
from core.checks import LOGIN_MIDDLEWARE, check_login_required
from core.models import User
from core.public_urls import is_public, iter_patterns, public_url_names

pytestmark = pytest.mark.django_db

PASSWORD = "correct-horse-battery-staple"
LOGIN = "/accounts/login/"


@pytest.fixture
def user():
    return User.objects.create_user("asha", password=PASSWORD)


def sign_in(client, username="asha", password=PASSWORD, **extra):
    return client.post(LOGIN, {"username": username, "password": password}, **extra)


def is_signed_in(client):
    return "_auth_user_id" in client.session


# --- every view needs login unless allow-listed -----------------------------


def test_public_urls_are_exactly_the_allow_list():
    assert public_url_names() == set(settings.PUBLIC_URL_NAMES)


def test_check_flags_public_view_not_on_allow_list():
    with override_settings(PUBLIC_URL_NAMES=["login"]):
        errors = check_login_required()
    assert {e.id for e in errors} == {"core.E002"}
    assert {e.msg.split("'")[1] for e in errors} == {
        "healthz",
        "business_logo",
        "admin:login",
        "setup",
        "two_factor",
        "password_forgot",
        "password_reset_confirm",
        "password_recover",
        "appointments:book",
        "appointments:book_service",
        "appointments:booking",
        "appointments:booking_cancel",
    }


def test_check_flags_missing_login_middleware():
    middleware = [m for m in settings.MIDDLEWARE if m != LOGIN_MIDDLEWARE]
    with override_settings(MIDDLEWARE=middleware):
        assert "core.E001" in {e.id for e in check_login_required()}


def test_every_other_url_redirects_signed_out_users(client):
    checked = []
    for name, view in iter_patterns():
        if is_public(view):
            continue
        try:
            url = reverse(name)
        except NoReverseMatch:
            continue  # needs URL arguments; covered by the static check above
        response = client.get(url)
        # The admin index uses the admin's own sign-in page; everything else uses ours.
        logins = (LOGIN, "/admin/login/") if name.startswith("admin:") else (LOGIN,)
        assert response.status_code == 302, name
        assert response["Location"].startswith(tuple(f"{u}?next=" for u in logins)), name
        checked.append(name)
    assert {"home", "logout", "admin:index"} <= set(checked)


@pytest.mark.parametrize("name", settings.PUBLIC_URL_NAMES)
def test_public_urls_load_signed_out(client, name):
    if name.startswith("appointments:"):
        # The booking page is public only while its module and online booking are on.
        from core.modules import enable
        from modules.appointments.models import BookingSettings

        enable("contacts")
        enable("appointments")
        BookingSettings.objects.create(online=True)
    if name == "business_logo":  # 404 until there is one
        from core import logo
        from core.testing import logo_upload

        logo.save(logo_upload())
    try:
        url = reverse(name)
    except NoReverseMatch:
        pytest.skip("needs a service or booking; covered in modules/appointments/tests")
    response = client.get(url)
    if name == "two_factor":  # only between the password and the code; else back to sign in
        assert response.status_code == 302 and response["Location"] == reverse("login")
    else:
        assert response.status_code == 200


# --- sign in and out --------------------------------------------------------


def test_sign_in_goes_home(client, user):
    response = sign_in(client)
    assert response.status_code == 302
    assert response["Location"] == "/"
    assert b"<small>asha" in client.get("/").content  # the user menu


def test_sign_in_ignores_username_case(client, user):
    sign_in(client, username="ASHA")
    assert is_signed_in(client)


def test_wrong_password_shows_error(client, user):
    response = sign_in(client, password="wrong")
    assert response.status_code == 200
    assert b"don't match" in response.content
    assert not is_signed_in(client)


def test_sign_in_returns_to_next(client, user):
    response = client.post(
        f"{LOGIN}?next=/admin/", {"username": "asha", "password": PASSWORD, "next": "/admin/"}
    )
    assert response["Location"] == "/admin/"


def test_next_to_another_site_is_ignored(client, user):
    data = {"username": "asha", "password": PASSWORD, "next": "https://evil.example/"}
    response = client.post(LOGIN, data)
    assert response["Location"] == "/"


def test_signed_in_user_skips_login_page(client, user):
    client.force_login(user)
    response = client.get(LOGIN)
    assert response.status_code == 302
    assert response["Location"] == "/"


def test_sign_out(client, user):
    client.force_login(user)
    response = client.post("/accounts/logout/")
    assert response["Location"] == LOGIN
    assert not is_signed_in(client)
    assert client.get("/").status_code == 302


def test_sign_out_needs_post(client, user):
    client.force_login(user)
    assert client.get("/accounts/logout/").status_code == 405
    assert is_signed_in(client)


# --- session timeout --------------------------------------------------------


def test_expired_session_signs_out(client, user):
    client.force_login(user)
    session = client.session
    session.set_expiry(timezone.now() - timedelta(seconds=1))
    session.save()
    response = client.get("/")
    assert response.status_code == 302
    assert response["Location"].startswith(LOGIN)


@pytest.mark.database_owner  # sessions in the database (team mode keeps them in files)
def test_activity_extends_session(client, user):
    client.force_login(user)
    key = client.session.session_key
    Session.objects.filter(pk=key).update(expire_date=timezone.now() + timedelta(minutes=1))
    client.get("/")
    remaining = Session.objects.get(pk=key).expire_date - timezone.now()
    assert remaining > timedelta(seconds=settings.SESSION_COOKIE_AGE - 60)


# --- lockout after repeated failures ----------------------------------------


def fail(client, times, username="asha", **extra):
    for _ in range(times):
        sign_in(client, username=username, password="wrong", **extra)


def test_locked_out_after_five_failures(client, user):
    fail(client, 5)
    response = sign_in(client)  # right password, still blocked
    assert response.status_code == 429
    assert b"Too many sign-in attempts" in response.content
    assert b"locked for 15 minutes" in response.content
    assert not is_signed_in(client)


def test_four_failures_then_success_resets_count(client, user):
    fail(client, 4)
    sign_in(client)
    assert is_signed_in(client)
    client.logout()
    fail(client, 4)
    sign_in(client)
    assert is_signed_in(client)


def test_username_case_cannot_dodge_lockout(client, user):
    for name in ["asha", "Asha", "ASHA", "aSha", "asHA"]:
        fail(client, 1, username=name)
    assert sign_in(client).status_code == 429


def test_lockout_is_per_username(client, user):
    User.objects.create_user("ravi", password=PASSWORD)
    fail(client, 5)
    sign_in(client, username="ravi")
    assert is_signed_in(client)


def test_lockout_is_per_address(client, user):
    fail(client, 5, REMOTE_ADDR="10.0.0.5")
    sign_in(client, REMOTE_ADDR="10.0.0.6")
    assert is_signed_in(client)


def test_lockout_ends_after_cooloff(client, user):
    from axes.models import AccessAttempt

    fail(client, 5)
    assert sign_in(client).status_code == 429
    past = timezone.now() - settings.AXES_COOLOFF_TIME - timedelta(seconds=1)
    AccessAttempt.objects.update(attempt_time=past)
    sign_in(client)
    assert is_signed_in(client)


@pytest.mark.parametrize(
    ("credentials", "post", "expected"),
    [
        ({"username": "  Asha "}, {}, "asha"),
        (None, {"username": "RAVI"}, "ravi"),
        ({}, {}, None),
    ],
)
def test_lockout_username(credentials, post, expected):
    request = RequestFactory().post("/", post)
    assert lockout_username(request, credentials) == expected
