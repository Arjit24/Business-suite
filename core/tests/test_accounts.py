import re

import pytest
from django.core import mail
from django.core.cache import cache
from django.urls import reverse

from core import accounts, mailer, two_factor
from core.models import AuditEntry, BusinessProfile, User
from core.roles import Role, assign_role, get_role

pytestmark = pytest.mark.django_db

GOOD = "a-Long-new-password-42"
EMAIL = {
    "host": "smtp.example.com",
    "port": 587,
    "security": "starttls",
    "username": "accounts",
    "password": "app-password",
    "from_email": "accounts@asha.example",
    "from_name": "Asha Tea House",
}


@pytest.fixture(autouse=True)
def business(settings, tmp_path):
    settings.SUITE_EMAIL_CONFIG = tmp_path / "email.json"
    profile = BusinessProfile.get()
    profile.name = "Asha Tea House"
    profile.save()
    cache.clear()


def person(username, role, password=GOOD, **fields):
    user = User.objects.create_user(username, password=password, **fields)
    assign_role(user, role)
    return User.objects.get(pk=user.pk)


@pytest.fixture
def asha():
    return person("asha", Role.OWNER, email="asha@asha.example")


# --- the Users page ---------------------------------------------------------------------


def test_owner_adds_someone_who_must_choose_a_password(client, asha):
    client.force_login(asha)
    page = client.post(
        reverse("user_add"),
        {"username": "ravi", "first_name": "Ravi", "email": "", "role": "staff"},
    )
    ravi = User.objects.get(username="ravi")
    temporary = re.search(rb'class="recovery-key mono">([A-Z0-9-]+)<', page.content).group(1)
    assert ravi.check_password(temporary.decode()) and ravi.must_change_password
    assert get_role(ravi) == Role.STAFF
    # Their first sign-in goes straight to choosing their own password.
    client.force_login(ravi)
    assert client.get("/").url == reverse("password_change")
    client.post(
        reverse("password_change"),
        {"old_password": temporary.decode(), "new_password1": GOOD, "new_password2": GOOD},
    )
    ravi.refresh_from_db()
    assert not ravi.must_change_password and ravi.check_password(GOOD)
    assert client.get("/").status_code == 200


def test_only_owners_manage_users(client):
    client.force_login(person("meera", Role.MANAGER))
    assert client.get(reverse("users")).status_code == 403
    assert client.get(reverse("user_add")).status_code == 403


def test_the_last_owner_stays_an_owner(asha):
    with pytest.raises(accounts.AccountError, match="only Owner"):
        accounts.update_user(
            asha, role=Role.MANAGER, is_active=True, first_name="", last_name="", email=""
        )
    second = person("kiran", Role.OWNER)
    accounts.update_user(
        second, role=Role.MANAGER, is_active=True, first_name="", last_name="", email=""
    )
    assert get_role(second) == Role.MANAGER
    with pytest.raises(accounts.AccountError, match="your own account"):
        accounts.update_user(
            asha, role=Role.OWNER, is_active=False, first_name="", last_name="", email="", by=asha
        )


def test_owner_resets_a_password_and_two_step(client, asha):
    ravi = person("ravi", Role.STAFF)
    two_factor.start_setup(ravi)
    two_factor.confirm_setup(
        ravi, two_factor.code_at(ravi.two_factor.secret, two_factor.current_step())
    )
    client.force_login(asha)
    page = client.post(reverse("user_edit", args=[ravi.pk]), {"action": "reset"})
    temporary = re.search(rb'class="recovery-key mono">([A-Z0-9-]+)<', page.content).group(1)
    ravi.refresh_from_db()
    assert ravi.check_password(temporary.decode()) and not ravi.check_password(GOOD)
    client.post(reverse("user_edit", args=[ravi.pk]), {"action": "two_factor_off"})
    assert not two_factor.is_on(ravi)
    changes = [e.changes for e in AuditEntry.objects.filter(object_id=str(ravi.pk))]
    assert {"password": [None, "reset by asha"]} in changes
    assert temporary.decode() not in str(changes)


def test_changing_your_password_needs_the_current_one(client, asha):
    client.force_login(asha)
    client.post(
        reverse("password_change"),
        {
            "old_password": "wrong",
            "new_password1": "x-Other-pass-99",
            "new_password2": "x-Other-pass-99",
        },
    )
    asha.refresh_from_db()
    assert asha.check_password(GOOD)


# --- forgotten passwords: email ----------------------------------------------------------


def test_emailed_link_resets_the_password(client, asha):
    mailer.save(EMAIL)
    page = client.post(reverse("password_forgot"), {"identifier": "ASHA@asha.example"})
    assert b"on its way" in page.content
    link = re.search(
        r"http://testserver(/accounts/password/reset/\S+/)", mail.outbox[-1].body
    ).group(1)
    form = client.get(link, follow=True)
    assert b"Choose a new password" in form.content
    client.post(
        form.redirect_chain[-1][0],
        {"new_password1": "x-Fresh-pass-77", "new_password2": "x-Fresh-pass-77"},
    )
    asha.refresh_from_db()
    assert asha.check_password("x-Fresh-pass-77")
    # The link works once.
    assert b"no longer works" in client.get(link, follow=True).content


def test_forgot_page_says_the_same_for_unknown_accounts(client, asha):
    mailer.save(EMAIL)
    page = client.post(reverse("password_forgot"), {"identifier": "nobody"})
    assert b"on its way" in page.content and not mail.outbox


def test_no_email_set_up_points_to_the_other_ways(client, asha):
    page = client.get(reverse("password_forgot"))
    assert b"hasn&#x27;t set up email" in page.content or b"hasn't set up email" in page.content
    assert reverse("password_recover").encode() in page.content
    assert accounts.forgot_password(None, "asha") == 0
    assert reverse("password_forgot").encode() in client.get(reverse("login")).content


# --- forgotten passwords: the Owner's recovery key ------------------------------------------


def test_recovery_key_resets_an_owner_and_is_used_up(client, asha):
    key = accounts.new_recovery_key(asha)
    form = {
        "username": "asha",
        "key": key.lower(),
        "new_password1": "x-Fresh-pass-77",
        "new_password2": "x-Fresh-pass-77",
    }
    page = client.post(reverse("password_recover"), form)
    asha.refresh_from_db()
    assert asha.check_password("x-Fresh-pass-77")
    assert b"Your password is changed" in page.content
    # The old key is used up; the page showed a new one.
    form["new_password1"] = form["new_password2"] = "x-Another-pass-55"
    page = client.post(reverse("password_recover"), form)
    assert b"don&#x27;t match" in page.content or b"don't match" in page.content


def test_recovery_key_tries_are_limited_and_logged(client, asha):
    accounts.new_recovery_key(asha)
    wrong = {
        "username": "asha",
        "key": "AAAA-AAAA-AAAA-AAAA-AAAA",
        "new_password1": GOOD + "x",
        "new_password2": GOOD + "x",
    }
    for _ in range(accounts.RECOVERY_TRIES):
        client.post(reverse("password_recover"), wrong)
    page = client.post(reverse("password_recover"), wrong)
    assert b"Too many tries" in page.content
    assert (
        AuditEntry.objects.filter(action=AuditEntry.Action.LOGIN_FAILED).count()
        == accounts.RECOVERY_TRIES
    )


def test_only_owners_have_recovery_keys(client):
    meera = person("meera", Role.MANAGER)
    with pytest.raises(accounts.AccountError):
        accounts.new_recovery_key(meera)
    client.force_login(meera)
    client.post(reverse("security"), {"action": "recovery_key"})
    assert not accounts.has_recovery_key(meera)


def test_owner_makes_a_key_on_the_security_page(client, asha):
    client.force_login(asha)
    assert b"None yet" in client.get(reverse("security")).content
    page = client.post(reverse("security"), {"action": "recovery_key"}, follow=True)
    assert b"Your recovery key" in page.content and accounts.has_recovery_key(asha)
