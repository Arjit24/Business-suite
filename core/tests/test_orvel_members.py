"""People's Orvel member numbers on the Users page (Phase 8 step 4,
core.orvel_members and core.accounts), against the fake accounts server."""

import json
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from django.urls import reverse

from core import account_tokens, accounts, orvel_account, orvel_members, team_login, team_roles
from core.models import BusinessProfile, User
from core.roles import Role, assign_role, get_role
from core.testing import FakeAccountsServer, frozen
from core.tests.conftest import PASSWORD as TEAM_PASSWORD
from core.tests.conftest import needs_postgres

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
PASSWORD = "a long enough password 42"
pytestmark = [pytest.mark.django_db, pytest.mark.database_owner]


@pytest.fixture
def server(tmp_path):
    fake = FakeAccountsServer()
    with fake.installed(tmp_path):
        yield fake


@pytest.fixture
def now():
    moment = [T0]
    with frozen(moment):
        yield moment


@pytest.fixture
def business(server, db):
    bid = server.add_business()
    profile = BusinessProfile.get()
    profile.name = "Leaf & Co"
    profile.orvel_business_id = bid
    profile.save()
    return bid


def make_user(username, role=Role.STAFF):
    user = User.objects.create_user(username, password=PASSWORD)
    assign_role(user, role)
    return user


def sign_in(client, user, password=PASSWORD):
    return client.post(reverse("login"), {"username": user.username, "password": password})


@pytest.fixture
def owner(client, server, business, now):
    """An Owner signed in and enrolled on this computer."""
    user = make_user("asha", Role.OWNER)
    user.number = server.add_member(business, "owner")
    sign_in(client, user)
    response = client.post(reverse("account_member"), {"member_number": user.number})
    assert response.url == reverse("home")
    user.refresh_from_db()
    return user


def add(client, username="sam", role="staff", **extra):
    return client.post(
        reverse("user_add"),
        {"username": username, "role": role, "first_name": "Sam", "last_name": "Lee", **extra},
    )


def number_on(response) -> str:
    text = response.content.decode()
    start = text.index('id="member-number">') + len('id="member-number">')
    return text[start : text.index("<", start)].replace("-", "")


def member_of(server, user) -> dict:
    return server.by_id(user.orvel_member_id)[1]


# --- labels --------------------------------------------------------------------------


def test_label_scheme_round_trip():
    number = "B7QK4M2X9TRDE61HPZ0W"
    label = orvel_members.encrypt_label("b7qk-4m2x-9trd-e61h-pz0w", "Priya Shah (priya)")
    assert "=" not in label and "Priya" not in label
    assert orvel_members.decrypt_label(number, label) == "Priya Shah (priya)"
    # The scheme written in the plan, done by hand (as the website will).
    raw = account_tokens.b64d(label)
    key = HKDF(hashes.SHA256(), 32, salt=None, info=b"orvel label v1").derive(number.encode())
    assert AESGCM(key).decrypt(raw[:12], raw[12:], None) == b"Priya Shah (priya)"
    with pytest.raises(ValueError):
        orvel_members.decrypt_label("B0000000000000000000", label)


# --- adding people ---------------------------------------------------------------------


def test_adding_someone_gives_them_a_number_once(client, server, business, owner):
    response = add(client)
    assert response.status_code == 200
    number = number_on(response)
    sam = User.objects.get(username="sam")
    assert sam.orvel_member_id and server.members[number]["id"] == sam.orvel_member_id
    assert server.members[number]["role"] == "staff"
    assert server.members[number]["label"] is None  # no business number kept here
    # Signed by the Owner's device, not with the business number.
    sent = server.headers[server.calls.index(("POST", "/v1/members"))]
    assert sent["Orvel-Device"] and sent["Orvel-Signature"] and "Authorization" not in sent
    assert number not in client.get(reverse("users")).content.decode()  # shown once
    assert "Has one" in client.get(reverse("users")).content.decode()


def test_adding_offline_is_refused(client, server, business, owner):
    server.down = True
    response = add(client)
    assert response.status_code == 200
    assert "Nothing was changed" in response.content.decode()
    assert not User.objects.filter(username="sam").exists()


def test_not_linked_adds_as_before(client, server, db):
    user = make_user("asha", Role.OWNER)
    client.force_login(user)
    response = add(client)
    assert response.status_code == 200 and 'id="member-number"' not in response.content.decode()
    assert User.objects.get(username="sam").orvel_member_id == ""
    assert server.calls == []


# --- the business number and labels ------------------------------------------------------


def keep(client, server, business, password=PASSWORD):
    return client.post(
        reverse("orvel_business_number"),
        {"business_number": server.business_number(business), "password": password},
    )


def test_business_number_kept_under_the_password(client, server, business, owner):
    assert keep(client, server, business, "wrong").status_code == 200
    wrong = client.post(
        reverse("orvel_business_number"),
        {"business_number": server.add_member(business), "password": PASSWORD},
    )
    assert "starts with B" in wrong.content.decode()
    assert keep(client, server, business).url == reverse("users")
    path = orvel_account.folder() / orvel_members.FILE_NAME
    assert server.business_number(business) not in path.read_text()
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    # Opened again at the next sign-in, and only with the right password.
    orvel_members.drop(owner.pk)
    assert orvel_members._open(owner, "wrong") is None
    client.logout()
    sign_in(client, owner)
    assert orvel_members.held_number(owner.pk) == server.business_number(business)


def test_labels_are_sent_encrypted(client, server, business, owner):
    keep(client, server, business)
    number = number_on(add(client))
    label = server.members[number]["label"]
    bn = server.business_number(business)
    assert orvel_members.decrypt_label(bn, label) == "Sam Lee (sam)"
    sam = User.objects.get(username="sam")
    client.post(
        reverse("user_edit", args=[sam.pk]),
        {
            "action": "save",
            "first_name": "Samir",
            "last_name": "Lee",
            "role": "staff",
            "is_active": "on",
            "username": "sam",
        },
    )
    assert orvel_members.decrypt_label(bn, member_of(server, sam)["label"]) == "Samir Lee (sam)"


def test_business_number_follows_password_changes(client, server, business, owner):
    keep(client, server, business)
    new = "another long password 77"
    response = client.post(
        reverse("password_change"),
        {"old_password": PASSWORD, "new_password1": new, "new_password2": new},
    )
    assert response.status_code == 302
    assert orvel_members._open(owner, new) == server.business_number(business)
    # A reset by someone else: it can't be opened any more, so it goes.
    other = make_user("kim", Role.OWNER)
    accounts.reset_to_temporary(owner, by=other)
    assert not orvel_members.has_kept_number(owner)


def test_business_number_stands_in_for_an_owner_device(client, server, business, owner):
    keep(client, server, business)
    server.devices.clear()  # this computer's Owner device isn't accepted any more
    number_on(add(client))
    posts = [
        h for c, h in zip(server.calls, server.headers, strict=True) if c == ("POST", "/v1/members")
    ]
    assert "Orvel-Device" in posts[0] and len(posts) == 2  # refused, then the business number
    sent = posts[-1]
    assert sent["Authorization"] == f"Business {server.business_number(business)}"


def test_no_owner_device_and_no_business_number(client, server, business, owner):
    orvel_account._drop(owner.pk)  # e.g. after a restart: the device key isn't open
    response = add(client)
    assert "keep the business number" in response.content.decode()
    assert not User.objects.filter(username="sam").exists()


# --- Owner actions ---------------------------------------------------------------------


def edit(client, person, **changes):
    data = {
        "action": "save",
        "first_name": person.first_name,
        "last_name": person.last_name,
        "role": (get_role(person) or Role.STAFF).name.lower(),
        "is_active": "on",
        "username": person.username,
    }
    data.update(changes)
    return client.post(
        reverse("user_edit", args=[person.pk]), {k: v for k, v in data.items() if v is not None}
    )


def test_reissue(client, server, business, owner):
    old = number_on(add(client))
    sam = User.objects.get(username="sam")
    response = client.post(reverse("user_edit", args=[sam.pk]), {"action": "member_number"})
    new = number_on(response)
    assert new != old and server.members[new]["id"] == sam.orvel_member_id
    assert old not in server.members
    with pytest.raises(orvel_account.AccountError):
        orvel_account.register(old)
    assert orvel_account.register(new).token.member_id == sam.orvel_member_id


def test_reissue_offline_is_refused(client, server, business, owner):
    old = number_on(add(client))
    sam = User.objects.get(username="sam")
    server.down = True
    response = client.post(
        reverse("user_edit", args=[sam.pk]), {"action": "member_number"}, follow=True
    )
    assert "Can&#x27;t reach Orvel" in response.content.decode()
    assert old in server.members


def test_revoke_then_reissue_switches_back_on(client, server, business, owner):
    number = number_on(add(client))
    sam = User.objects.get(username="sam")
    client.post(reverse("user_edit", args=[sam.pk]), {"action": "switch_off"})
    sam.refresh_from_db()
    assert not sam.is_active and server.members[number]["status"] == "revoked"
    # Switching back on needs a new number.
    response = edit(client, sam, role="staff", is_active="on")
    assert "Give them a new" in response.content.decode()
    new = number_on(client.post(reverse("user_edit", args=[sam.pk]), {"action": "member_number"}))
    sam.refresh_from_db()
    assert sam.is_active and server.members[new]["status"] == "active"


def test_revoke_offline_is_refused(client, server, business, owner):
    number = number_on(add(client))
    sam = User.objects.get(username="sam")
    server.down = True
    client.post(reverse("user_edit", args=[sam.pk]), {"action": "switch_off"})
    sam.refresh_from_db()
    assert sam.is_active and server.members[number]["status"] == "active"
    response = edit(client, sam, is_active=None)  # unticked: switch off through the form
    assert "Nothing was changed" in response.content.decode()
    sam.refresh_from_db()
    assert sam.is_active


def test_role_change(client, server, business, owner):
    number = number_on(add(client))
    sam = User.objects.get(username="sam")
    server.down = True
    response = edit(client, sam, role="manager")
    assert "Nothing was changed" in response.content.decode()
    assert get_role(User.objects.get(pk=sam.pk)) == Role.STAFF
    server.down = False
    assert edit(client, sam, role="manager").status_code == 302
    assert server.members[number]["role"] == "manager"
    assert get_role(User.objects.get(pk=sam.pk)) == Role.MANAGER


def test_last_owner_on_the_server(client, server, business, owner):
    # Two Owners here, but kim's number is only a Staff one on the server.
    number_on(add(client, "kim", "staff"))
    kim = User.objects.get(username="kim")
    assign_role(kim, Role.OWNER)
    response = edit(client, owner, role="manager")
    assert "only active Owner" in response.content.decode()
    assert get_role(User.objects.get(pk=owner.pk)) == Role.OWNER
    assert server.member(owner.number)["role"] == "owner"


def test_last_owner_here(client, server, business, owner):
    response = edit(client, owner, role="staff")
    assert "only Owner" in response.content.decode()
    assert not any(method == "PATCH" for method, _ in server.calls)


# --- the Owner's sync ----------------------------------------------------------------------


def test_sync_applies_revocations_and_roles(client, server, business, owner, now):
    sam_number = number_on(add(client))
    kim_number = number_on(add(client, "kim"))
    server.revoke(sam_number)
    server.set_role(kim_number, "manager")
    now[0] = T0 + timedelta(hours=5)
    done = orvel_account.refresh_due()
    assert f"{owner.pk}: synced" in done
    assert any("sam switched off" in line for line in done)
    assert not User.objects.get(username="sam").is_active
    assert get_role(User.objects.get(username="kim")) == Role.MANAGER
    # The server never demotes the last Owner here.
    assert (
        accounts.apply_orvel_members(
            [{"id": owner.orvel_member_id, "role": "staff", "status": "active"}]
        )
        == []
    )
    assert get_role(User.objects.get(pk=owner.pk)) == Role.OWNER


def test_member_listing_is_signed_and_checked(client, server, business, owner):
    listed = orvel_members.members(owner)
    assert [m["id"] for m in listed] == [owner.orvel_member_id]
    assert json.dumps(listed)  # plain JSON


# --- team mode (Postgres) ------------------------------------------------------------------


@needs_postgres
def test_team_mode_sync_changes_database_logins(client, server, now, team_owner, team_on):
    from core.tests.test_team_logins import connect, login_of, own_secret

    bid = server.add_business()
    profile = BusinessProfile.get()
    profile.orvel_business_id = bid
    profile.save()
    team_owner.orvel_member_id = server.member(server.add_member(bid, "owner"))["id"]
    team_owner.save()
    response = sign_in(client, team_owner, TEAM_PASSWORD)
    assert response.status_code == 302, response.content.decode()[-3000:]
    owner_login = login_of(client)
    orvel_members.keep_number(team_owner, server.business_number(bid), TEAM_PASSWORD)
    with team_login.as_login(owner_login):
        sam, sam_password = accounts.add_user(username="sam", role=Role.STAFF, by=team_owner)
        kim, kim_password = accounts.add_user(username="kim", role=Role.STAFF, by=team_owner)
    kim_secret = own_secret("kim", kim_password)
    with connect(team_on, *kim_secret) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute("SELECT count(*) FROM core_auditentry")  # Managers and Owners only

    # Changed elsewhere (the website): Sam revoked, Kim made a Manager.
    server.revoke(sam.member_number)
    server.set_role(kim.member_number, "manager")
    done = accounts.sync_orvel_members(team_owner.pk)
    assert "sam switched off (number revoked)" in done and "kim is now Manager" in done
    assert team_roles.login_state(team_on, sam.pk) == "off"
    with pytest.raises(psycopg.OperationalError):
        connect(team_on, *own_secret("sam", sam_password)).close()
    with connect(team_on, *kim_secret) as conn:
        conn.execute("SELECT count(*) FROM core_auditentry")
    assert not User.objects.get(pk=sam.pk).is_active
    assert get_role(User.objects.get(pk=kim.pk)) == Role.MANAGER


def test_team_mode_sync_needs_the_admin_login(server, business, owner, settings):
    settings.SUITE_TEAM = {"host": "h", "name": "db", "gate_role": "g"}
    assert accounts.sync_orvel_members(owner.pk) == ["members not synced: no admin login held here"]
