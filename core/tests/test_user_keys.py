"""Each person's key pair (core.user_keys): sealing, and keeping the locks in
step with passwords so nothing sealed to someone is ever lost."""

import re

import pytest
from django.core import mail
from django.core.cache import cache
from django.urls import reverse

from core import accounts, mailer, testing, user_keys
from core.models import BusinessProfile, KeyWrap, User, UserKey
from core.roles import Role, assign_role

pytestmark = pytest.mark.django_db

GOOD = "a-Long-new-password-42"


@pytest.fixture(autouse=True)
def business(settings, tmp_path):
    settings.SUITE_EMAIL_CONFIG = tmp_path / "email.json"
    profile = BusinessProfile.get()
    profile.name = "Asha Tea House"
    profile.save()
    cache.clear()
    user_keys.forget_all()


def person(username, role, password=GOOD):
    user = User.objects.create_user(username, password=password, email=f"{username}@x.example")
    assign_role(user, role)
    return User.objects.get(pk=user.pk)


@pytest.fixture
def asha():
    return person("asha", Role.OWNER)


def opens(user, private: bytes) -> bool:
    """Does `private` open what is sealed to `user`'s current key?"""
    key = user_keys.current_key(user)
    sealed = user_keys.seal(key.public_key, b"hello", "test")
    try:
        return user_keys.open_sealed(private, sealed, "test") == b"hello"
    except user_keys.CantOpen:
        return False


def sign_in(client, username, password=GOOD):
    return client.post(reverse("login"), {"username": username, "password": password})


def test_sealing_opens_only_with_the_right_key_and_context(asha):
    held = testing.unlock_keys(_signed_in(asha), asha, GOOD)
    ((key_id, private),) = held.keys.items()
    key = UserKey.objects.get(pk=key_id)
    sealed = user_keys.seal(key.public_key, b"secret", "people:hr")
    assert user_keys.open_sealed(private, sealed, "people:hr") == b"secret"
    with pytest.raises(user_keys.CantOpen):
        user_keys.open_sealed(private, sealed, "people:other")
    with pytest.raises(user_keys.CantOpen):
        user_keys.open_sealed(user_keys.new_secret(), sealed, "people:hr")
    data = user_keys.encrypt(user_keys.new_secret(), b"x", "a")
    with pytest.raises(user_keys.CantOpen):
        user_keys.decrypt(user_keys.new_secret(), data, "a")


def _signed_in(user):
    from django.test import Client

    client = Client()
    client.force_login(user)
    return client


def test_signing_in_makes_a_key_pair_once_and_holds_it(client, asha):
    sign_in(client, "asha")
    key = user_keys.current_key(asha)
    assert key is not None and KeyWrap.objects.filter(key=key, kind="password").exists()
    token = client.session[user_keys.SESSION_KEY]
    held = user_keys._find(token)
    assert held.user_id == str(asha.pk) and opens(asha, held.keys[str(key.pk)])
    # Never in the session or the database in the clear.
    assert str(held.keys[str(key.pk)]) not in str(dict(client.session))
    client.post(reverse("logout"))
    assert user_keys._find(token) is None  # signing out forgets them
    sign_in(client, "asha")
    assert UserKey.objects.filter(user=asha).count() == 1


def test_keys_wait_for_the_two_step_code(client, asha):
    from core import two_factor

    two_factor.start_setup(asha)
    two_factor.confirm_setup(
        asha, two_factor.code_at(asha.two_factor.secret, two_factor.current_step())
    )
    sign_in(client, "asha")  # the code is still to come
    request = _request()
    request.session = client.session
    seen = []
    user_keys.UserKeysMiddleware(lambda r: seen.append(user_keys.current()))(request)
    assert seen == [None]


def test_changing_your_password_keeps_your_key(client, asha):
    sign_in(client, "asha")
    key = user_keys.current_key(asha)
    held = user_keys._find(client.session[user_keys.SESSION_KEY])
    private = held.keys[str(key.pk)]
    user_keys.forget_all()  # Orvel restarted: the old password opens it again first
    client.post(
        reverse("password_change"),
        {
            "old_password": GOOD,
            "new_password1": "x-Other-pass-99",
            "new_password2": "x-Other-pass-99",
        },
    )
    assert user_keys.current_key(asha) == key
    assert user_keys._open(key, "password", "x-Other-pass-99") == private
    assert user_keys._open(key, "password", GOOD) is None


def test_a_reset_retires_the_key_and_the_old_password_still_opens_it(client, asha):
    ravi = person("ravi", Role.MANAGER)
    testing.unlock_keys(_signed_in(ravi), ravi, GOOD)
    old = user_keys.current_key(ravi)
    client.force_login(asha)
    page = client.post(reverse("user_edit", args=[ravi.pk]), {"action": "reset"})
    temporary = re.search(rb'class="recovery-key mono">([A-Z0-9-]+)<', page.content).group(1)
    old.refresh_from_db()
    new = user_keys.current_key(ravi)
    assert old.retired_at and new != old
    assert user_keys._open(new, "password", temporary.decode()) is not None
    # Kept, not deleted: the unlock page opens it with the old password.
    ravi.refresh_from_db()
    ravi_client = _signed_in(ravi)
    testing.unlock_keys(ravi_client, ravi, temporary.decode())
    ravi_client.post(
        reverse("password_change"),
        {
            "old_password": temporary.decode(),
            "new_password1": "x-Ravis-own-pass-3",
            "new_password2": "x-Ravis-own-pass-3",
        },
    )
    assert user_keys.current_key(ravi) == new  # locked again under the new password
    page = ravi_client.post(reverse("unlock"), {"password": GOOD, "next": "/"})
    assert page.status_code == 302 and page.url == "/"
    held = user_keys._find(ravi_client.session[user_keys.SESSION_KEY])
    assert str(old.pk) in held.keys and str(new.pk) in held.keys


def test_unlock_page_after_a_restart_and_wrong_passwords(client, asha):
    sign_in(client, "asha")
    user_keys.forget_all()
    assert b"type your password once more" in client.get(reverse("unlock")).content
    page = client.post(reverse("unlock"), {"password": "nope"})
    assert b"isn&#x27;t your password" in page.content
    assert client.post(reverse("unlock"), {"password": GOOD}).status_code == 302
    assert user_keys._find(client.session[user_keys.SESSION_KEY]).keys
    for _ in range(5):
        client.post(reverse("unlock"), {"password": "nope"})
    assert b"Too many tries" in client.post(reverse("unlock"), {"password": GOOD}).content


def test_a_password_changed_outside_orvel_retires_the_key(client, asha):
    sign_in(client, "asha")
    old = user_keys.current_key(asha)
    client.logout()
    asha.set_password("x-Changed-by-hand-1")  # manage.py changepassword
    asha.save()
    sign_in(client, "asha", "x-Changed-by-hand-1")
    old.refresh_from_db()
    assert old.retired_at and user_keys.current_key(asha) != old


def test_emailed_link_retires_the_key(client, asha):
    sign_in(client, "asha")
    old = user_keys.current_key(asha)
    client.logout()
    mailer.save(
        {
            "host": "smtp.example.com",
            "port": 587,
            "security": "starttls",
            "username": "a",
            "password": "b",
            "from_email": "a@asha.example",
            "from_name": "Asha",
        }
    )
    client.post(reverse("password_forgot"), {"identifier": "asha"})
    link = re.search(r"http://testserver(/accounts/password/reset/\S+/)", mail.outbox[-1].body)
    form = client.get(link.group(1), follow=True)
    client.post(
        form.redirect_chain[-1][0],
        {"new_password1": "x-Fresh-pass-77", "new_password2": "x-Fresh-pass-77"},
    )
    old.refresh_from_db()
    new = user_keys.current_key(asha)
    assert old.retired_at and user_keys._open(new, "password", "x-Fresh-pass-77")


def test_the_recovery_key_keeps_the_owners_key(client, asha):
    held = testing.unlock_keys(_signed_in(asha), asha, GOOD)
    key = user_keys.current_key(asha)
    private = held.keys[str(key.pk)]
    with user_keys.using(held):
        recovery = accounts.new_recovery_key(asha)
    assert user_keys.has_recovery_lock(asha)
    client.post(
        reverse("password_recover"),
        {
            "username": "asha",
            "key": recovery.lower(),
            "new_password1": "x-Fresh-pass-77",
            "new_password2": "x-Fresh-pass-77",
        },
    )
    assert user_keys.current_key(asha) == key
    assert user_keys._open(key, "password", "x-Fresh-pass-77") == private
    assert user_keys.has_recovery_lock(asha)  # under the new recovery key


def test_the_recovery_key_opens_a_key_retired_by_another_owners_reset(client, asha):
    held = testing.unlock_keys(_signed_in(asha), asha, GOOD)
    old = user_keys.current_key(asha)
    with user_keys.using(held):
        recovery = accounts.new_recovery_key(asha)
    meera = person("meera", Role.OWNER)
    accounts.reset_to_temporary(asha, by=meera)
    old.refresh_from_db()
    assert old.retired_at
    calls = []
    from core import hooks

    original = hooks.collect

    def spy(name, *args, **kwargs):
        if name == "keys.sync":
            calls.append(dict(user_keys.private_keys()))
        return original(name, *args, **kwargs)

    hooks.collect = spy
    try:
        accounts.recover(_request(), "asha", recovery, "x-Fresh-pass-77")
    finally:
        hooks.collect = original
    # The sync after recovery holds the retired key too, to re-seal from it.
    assert any(str(old.pk) in found for found in calls)


def _request():
    from django.test import RequestFactory

    return RequestFactory().post("/")


def test_new_recovery_key_without_an_open_key_drops_the_old_lock(asha):
    held = testing.unlock_keys(_signed_in(asha), asha, GOOD)
    with user_keys.using(held):
        accounts.new_recovery_key(asha)
    assert user_keys.has_recovery_lock(asha)
    accounts.new_recovery_key(asha)  # nothing open here: the old lock would be stale
    assert not user_keys.has_recovery_lock(asha)


def test_new_accounts_get_a_key_under_their_temporary_password(asha):
    user, password = accounts.add_user(username="priya", role=Role.STAFF, by=asha)
    key = user_keys.current_key(user)
    assert user_keys._open(key, "password", password) is not None
