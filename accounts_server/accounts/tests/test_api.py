import json
from datetime import datetime, timedelta
from unittest import mock

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.test import override_settings
from django.utils import timezone

from accounts import numbers, signing, turnstile
from accounts.models import Business, Challenge, Device, Member
from accounts.signing import b64encode


def claims_of(token):
    return signing.verify_token(token)


# --- Creating a business ------------------------------------------------------------------


def test_create_business_gives_numbers_once_and_stores_only_hashes(api):
    created = api.create_business(label=b64encode(b"sealed label"))
    business_number, member_number = created["business_number"], created["member_number"]
    numbers.normalise(business_number, "B")
    numbers.normalise(member_number, "M")
    assert created["role"] == "owner"

    business = Business.objects.get(pk=created["business_id"])
    owner = Member.objects.get(pk=created["member_id"])
    assert business.number_hash == numbers.number_hash(business_number)
    assert owner.number_hash == numbers.number_hash(member_number)
    assert owner.number_tail == member_number[-4:]
    assert bytes(owner.label) == b"sealed label"
    for row in (business, owner):
        stored = json.dumps({f.name: str(getattr(row, f.attname)) for f in row._meta.fields})
        assert business_number not in stored and member_number not in stored


@override_settings(ACCOUNTS_TURNSTILE_REQUIRED=True, ACCOUNTS_TURNSTILE_SECRET="s3cret")
def test_create_business_checks_turnstile_without_sending_the_address(api):
    with mock.patch.object(turnstile, "_post", return_value=b'{"success": false}') as post:
        response = api.call("POST", "/v1/businesses", {"turnstile_token": "bad"})
    assert response.status_code == 403
    assert response.json()["error"] == "turnstile_failed"
    sent = post.call_args.args[1].decode()
    assert "remoteip" not in sent and "secret=s3cret" in sent and "response=bad" in sent
    assert not Business.objects.exists()

    with mock.patch.object(turnstile, "_post", return_value=b'{"success": true}'):
        assert api.call("POST", "/v1/businesses", {"turnstile_token": "ok"}).status_code == 201

    with mock.patch.object(turnstile, "_post", side_effect=OSError("down")):
        assert api.call("POST", "/v1/businesses", {"turnstile_token": "ok"}).status_code == 403

    assert api.call("POST", "/v1/businesses", {}).status_code == 403


# --- Devices and tokens -------------------------------------------------------------------


def test_enrol_a_device_returns_a_signed_token(api):
    created = api.create_business()
    response, key = api.enrol(created["member_number"].lower())
    assert response.status_code == 201
    data = response.json()
    claims = claims_of(data["token"])
    assert claims["business_id"] == created["business_id"] == data["business_id"]
    assert claims["member_id"] == created["member_id"] == data["member_id"]
    assert claims["device_id"] == data["device_id"]
    assert claims["role"] == "owner" and claims["status"] == "active"
    assert claims["kid"] == signing.current_key().kid
    issued = datetime.fromisoformat(claims["iat"])
    assert datetime.fromisoformat(claims["sync_by"]) - issued == timedelta(days=2)
    assert datetime.fromisoformat(claims["read_only_after"]) - issued == timedelta(days=14)
    device = Device.objects.get(pk=data["device_id"])
    assert bytes(device.public_key) == signing.public_bytes(key.public_key())


@override_settings(ACCOUNTS_SYNC_DAYS=1, ACCOUNTS_READ_ONLY_DAYS=30)
def test_token_lifetimes_come_from_settings(api):
    created = api.create_business()
    response, _ = api.enrol(created["member_number"])
    claims = claims_of(response.json()["token"])
    issued = datetime.fromisoformat(claims["iat"])
    assert datetime.fromisoformat(claims["sync_by"]) - issued == timedelta(days=1)
    assert datetime.fromisoformat(claims["read_only_after"]) - issued == timedelta(days=30)


@pytest.mark.parametrize(
    "public_key", [None, "", "AAAA", b64encode(b"x" * 31), b64encode(b"x" * 33), "A" * 43 + "="]
)
def test_enrol_refuses_bad_keys(api, public_key):
    created = api.create_business()
    response = api.call(
        "POST", "/v1/devices", {"member_number": created["member_number"], "public_key": public_key}
    )
    assert response.status_code == 400


def test_the_same_device_key_cannot_be_enrolled_twice(api, business):
    response, _ = api.enrol(business["member_number"], business["key"])
    assert response.status_code == 400


def test_challenge_and_refresh(api, business):
    response = api.refresh(business["device_id"], business["key"])
    assert response.status_code == 200
    claims = claims_of(response.json()["token"])
    assert claims["device_id"] == business["device_id"] and claims["role"] == "owner"
    assert Device.objects.get(pk=business["device_id"]).last_sync_at is not None


def test_a_challenge_works_only_once(api, business):
    nonce = api.nonce()
    assert api.refresh(business["device_id"], business["key"], nonce).status_code == 200
    replay = api.refresh(business["device_id"], business["key"], nonce)
    assert replay.status_code == 401 and replay.json()["error"] == "bad_challenge"


def test_an_unknown_or_expired_challenge_is_refused(api, business):
    made_up = b64encode(b"n" * 32)
    assert api.refresh(business["device_id"], business["key"], made_up).status_code == 401
    nonce = api.nonce()
    Challenge.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    response = api.refresh(business["device_id"], business["key"], nonce)
    assert response.json()["error"] == "bad_challenge"


def test_a_signature_from_another_key_is_refused_and_spends_the_nonce(api, business):
    nonce = api.nonce()
    response = api.refresh(business["device_id"], Ed25519PrivateKey.generate(), nonce)
    assert response.status_code == 401 and response.json()["error"] == "bad_signature"
    assert api.refresh(business["device_id"], business["key"], nonce).status_code == 401


def test_a_signature_for_another_device_is_refused(api, business):
    second, second_key = api.enrol(business["member_number"])
    nonce = api.nonce()
    from accounts import services

    signature = business["key"].sign(services.token_message(business["device_id"], nonce))
    response = api.call(
        "POST",
        "/v1/tokens",
        {
            "device_id": second.json()["device_id"],
            "nonce": nonce,
            "signature": b64encode(signature),
        },
    )
    assert response.json()["error"] == "bad_signature"


def test_unknown_device(api, db):
    response = api.refresh("6f1d5b2e-0000-4000-8000-000000000000", Ed25519PrivateKey.generate())
    assert response.status_code == 404
    response = api.refresh("not-a-uuid", Ed25519PrivateKey.generate())
    assert response.status_code == 404


def test_repeated_bad_signatures_slow_down(api, business):
    stranger = Ed25519PrivateKey.generate()
    with override_settings(ACCOUNTS_FAILURES_BEFORE_DELAY=2):
        for _ in range(2):
            assert api.refresh(business["device_id"], stranger).status_code == 401
        blocked = api.refresh(business["device_id"], business["key"])
    assert blocked.status_code == 429 and int(blocked["Retry-After"]) >= 1


# --- Wrong numbers ------------------------------------------------------------------------


def test_wrong_and_malformed_numbers(api, db):
    response, _ = api.enrol(numbers.display(numbers.new_number(numbers.MEMBER)))
    assert response.status_code == 401 and response.json()["error"] == "unknown_number"
    response, _ = api.enrol("M123")
    assert response.status_code == 400
    created = api.create_business()
    response, _ = api.enrol(created["business_number"])  # a business number is not a member's
    assert response.status_code == 400
    response = api.as_business("GET", "/v1/members", created["member_number"])
    assert response.status_code == 400
    wrong = numbers.new_number(numbers.BUSINESS)
    assert api.as_business("GET", "/v1/members", wrong).status_code == 401


def test_guessing_one_number_again_and_again_is_slowed_down(api, db):
    guess = numbers.new_number(numbers.MEMBER)
    with override_settings(ACCOUNTS_FAILURES_BEFORE_DELAY=3):
        for _ in range(3):
            assert api.enrol(guess)[0].status_code == 401
        response, _ = api.enrol(guess)
    assert response.status_code == 429


def test_number_tries_are_limited_per_address(api, db):
    with override_settings(ACCOUNTS_RATE_LIMITS={"number": (3, 60)}):
        codes = [api.enrol(numbers.new_number("M"))[0].status_code for _ in range(4)]
    assert codes == [401, 401, 401, 429]


def test_limits_are_per_address(api, client, db):
    limits = {"challenge": (1, 60)}
    with override_settings(ACCOUNTS_RATE_LIMITS=limits, ACCOUNTS_CLIENT_IP_HEADER=""):
        assert client.get("/v1/challenge", REMOTE_ADDR="192.0.2.1").status_code == 200
        assert client.get("/v1/challenge", REMOTE_ADDR="192.0.2.1").status_code == 429
        assert client.get("/v1/challenge", REMOTE_ADDR="192.0.2.2").status_code == 200
    with override_settings(ACCOUNTS_RATE_LIMITS=limits):  # behind Cloudflare
        headers = {"CF-Connecting-IP": "198.51.100.7"}
        assert client.get("/v1/challenge", headers=headers).status_code == 200
        assert client.get("/v1/challenge", headers=headers).status_code == 429


# --- Owner actions ------------------------------------------------------------------------


def test_owner_adds_and_lists_members_with_the_business_number(api, business):
    number = business["business_number"]
    added = api.as_business(
        "POST", "/v1/members", numbers.display(number).lower(), {"role": "staff", "label": "bGFi"}
    )
    assert added.status_code == 201
    member_number = added.json()["member_number"]
    numbers.normalise(member_number, "M")

    listed = api.as_business("GET", "/v1/members", number).json()
    assert listed["business_id"] == business["business_id"]
    by_id = {m["id"]: m for m in listed["members"]}
    staff = by_id[added.json()["member_id"]]
    assert staff["role"] == "staff" and staff["label"] == "bGFi" and staff["devices"] == []
    assert staff["number_tail"] == member_number[-4:]
    owner = by_id[business["member_id"]]
    assert [d["id"] for d in owner["devices"]] == [business["device_id"]]
    assert owner["label"] is None


def test_owner_acts_with_a_device_signature(api, business):
    response = api.as_device(
        "POST", "/v1/members", business["device_id"], business["key"], {"role": "manager"}
    )
    assert response.status_code == 201
    listed = api.as_device("GET", "/v1/members", business["device_id"], business["key"])
    assert listed.status_code == 200 and len(listed.json()["members"]) == 2


def test_a_device_signature_covers_the_exact_request(api, business):
    from accounts import services

    nonce = api.nonce()
    signed = services.request_message(
        business["device_id"], nonce, "POST", "/v1/members", b'{"role": "staff"}'
    )
    headers = {
        "Orvel-Device": business["device_id"],
        "Orvel-Nonce": nonce,
        "Orvel-Signature": b64encode(business["key"].sign(signed)),
    }
    response = api.call("POST", "/v1/members", {"role": "owner"}, **headers)  # body changed
    assert response.status_code == 401 and response.json()["error"] == "bad_signature"
    assert Member.objects.count() == 1


def test_a_signed_request_cannot_be_replayed(api, business):
    nonce = api.nonce()
    first = api.as_device("GET", "/v1/members", business["device_id"], business["key"], nonce=nonce)
    assert first.status_code == 200
    again = api.as_device("GET", "/v1/members", business["device_id"], business["key"], nonce=nonce)
    assert again.status_code == 401 and again.json()["error"] == "bad_challenge"


def test_only_owners_act(api, business):
    added = api.as_business("POST", "/v1/members", business["business_number"], {"role": "manager"})
    response, key = api.enrol(added.json()["member_number"])
    device_id = response.json()["device_id"]
    refused = api.as_device("GET", "/v1/members", device_id, key)
    assert refused.status_code == 403 and refused.json()["error"] == "not_authorised"
    assert api.call("GET", "/v1/members").status_code == 401


def test_owners_reach_only_their_own_business(api, business):
    other = api.create_business()
    other_member = other["member_id"]
    number = business["business_number"]
    path = f"/v1/members/{other_member}"
    assert api.as_business("PATCH", path, number, {"role": "staff"}).status_code == 404
    assert api.as_business("POST", f"{path}/reissue", number).status_code == 404
    other_device, _ = api.enrol(other["member_number"])
    device_path = f"/v1/devices/{other_device.json()['device_id']}"
    assert api.as_business("DELETE", device_path, number).status_code == 404
    assert Device.objects.get(pk=other_device.json()["device_id"]).status == "active"


def test_role_change_reaches_the_next_token(api, business):
    number = business["business_number"]
    added = api.as_business("POST", "/v1/members", number, {"role": "staff"}).json()
    response, key = api.enrol(added["member_number"])
    device_id = response.json()["device_id"]
    assert claims_of(response.json()["token"])["role"] == "staff"

    changed = api.as_business(
        "PATCH", f"/v1/members/{added['member_id']}", number, {"role": "manager"}
    )
    assert changed.status_code == 200 and changed.json()["role"] == "manager"
    assert claims_of(api.refresh(device_id, key).json()["token"])["role"] == "manager"


def test_bad_member_changes(api, business):
    path = f"/v1/members/{business['member_id']}"
    number = business["business_number"]
    assert api.as_business("PATCH", path, number, {"role": "boss"}).status_code == 400
    assert api.as_business("PATCH", path, number, {"status": "active"}).status_code == 400
    assert api.as_business("PATCH", path, number, {}).status_code == 400
    assert api.as_business("PATCH", path, number, {"label": "x" * 2000}).status_code == 400
    cleared = api.as_business("PATCH", path, number, {"label": None})
    assert cleared.status_code == 200 and cleared.json()["label"] is None


def test_revoking_a_member_stops_their_devices(api, business):
    number = business["business_number"]
    added = api.as_business("POST", "/v1/members", number, {"role": "staff"}).json()
    response, key = api.enrol(added["member_number"])
    device_id = response.json()["device_id"]

    revoked = api.as_business(
        "PATCH", f"/v1/members/{added['member_id']}", number, {"status": "revoked"}
    )
    assert revoked.status_code == 200 and revoked.json()["status"] == "revoked"
    refresh = api.refresh(device_id, key)
    assert refresh.status_code == 403 and refresh.json()["error"] == "revoked"
    again, _ = api.enrol(added["member_number"])
    assert again.status_code == 403 and again.json()["error"] == "revoked"


def test_removing_a_device(api, business):
    number = business["business_number"]
    second, second_key = api.enrol(business["member_number"])
    device_id = second.json()["device_id"]
    response = api.as_business("DELETE", f"/v1/devices/{device_id}", number)
    assert response.status_code == 204
    assert api.refresh(device_id, second_key).json()["error"] == "revoked"
    assert api.refresh(business["device_id"], business["key"]).status_code == 200
    # A removed Owner device can't act for the business any more.
    refused = api.as_device("GET", "/v1/members", device_id, second_key)
    assert refused.status_code == 403


def test_reissue_revokes_the_old_number_and_devices(api, business):
    number = business["business_number"]
    added = api.as_business("POST", "/v1/members", number, {"role": "staff"}).json()
    response, key = api.enrol(added["member_number"])
    device_id = response.json()["device_id"]

    reissued = api.as_business("POST", f"/v1/members/{added['member_id']}/reissue", number)
    assert reissued.status_code == 200
    new_number = reissued.json()["member_number"]
    assert reissued.json()["member_id"] == added["member_id"]
    assert new_number != added["member_number"]

    assert api.refresh(device_id, key).json()["error"] == "revoked"
    old, _ = api.enrol(added["member_number"])
    assert old.status_code == 401  # the old number is simply unknown now
    new, _ = api.enrol(new_number)
    assert new.status_code == 201
    assert claims_of(new.json()["token"])["member_id"] == added["member_id"]


def test_reissue_brings_back_a_revoked_member(api, business):
    number = business["business_number"]
    added = api.as_business("POST", "/v1/members", number, {"role": "staff"}).json()
    path = f"/v1/members/{added['member_id']}"
    api.as_business("PATCH", path, number, {"status": "revoked"})
    reissued = api.as_business("POST", f"{path}/reissue", number).json()
    assert api.enrol(reissued["member_number"])[0].status_code == 201


def test_an_owner_reissues_their_own_number_with_the_business_number(api, business):
    number = business["business_number"]
    path = f"/v1/members/{business['member_id']}/reissue"
    reissued = api.as_business("POST", path, number)
    assert reissued.status_code == 200
    assert api.refresh(business["device_id"], business["key"]).json()["error"] == "revoked"
    assert api.enrol(reissued.json()["member_number"])[0].status_code == 201


def test_the_last_owner_cannot_be_demoted_or_revoked(api, business):
    number = business["business_number"]
    path = f"/v1/members/{business['member_id']}"
    for change in ({"role": "manager"}, {"status": "revoked"}):
        response = api.as_business("PATCH", path, number, change)
        assert response.status_code == 409 and response.json()["error"] == "last_owner"
    assert Member.objects.get(pk=business["member_id"]).role == "owner"

    second = api.as_business("POST", "/v1/members", number, {"role": "owner"}).json()
    assert api.as_business("PATCH", path, number, {"role": "manager"}).status_code == 200
    second_path = f"/v1/members/{second['member_id']}"
    assert api.as_business("PATCH", second_path, number, {"role": "staff"}).status_code == 409


def test_a_revoked_owner_does_not_count(api, business):
    number = business["business_number"]
    second = api.as_business("POST", "/v1/members", number, {"role": "owner"}).json()
    second_path = f"/v1/members/{second['member_id']}"
    assert api.as_business("PATCH", second_path, number, {"status": "revoked"}).status_code == 200
    path = f"/v1/members/{business['member_id']}"
    assert api.as_business("PATCH", path, number, {"role": "staff"}).status_code == 409


def test_a_closed_business_is_revoked_everywhere(api, business):
    Business.objects.filter(pk=business["business_id"]).update(status="closed")
    assert api.refresh(business["device_id"], business["key"]).json()["error"] == "revoked"
    assert api.as_business("GET", "/v1/members", business["business_number"]).status_code == 403
    assert api.enrol(business["member_number"])[0].status_code == 403


# --- Keys ---------------------------------------------------------------------------------


def test_key_rotation(api, business):
    old_token = business["token"]
    old_secret = signing.key_ring()[-1]
    new = Ed25519PrivateKey.generate()
    from django.conf import settings

    ring_text = f"{settings.ACCOUNTS_SIGNING_KEYS}\n{signing.paserk_secret(new)}"
    with override_settings(ACCOUNTS_SIGNING_KEYS=ring_text):
        keys = api.client.get("/v1/keys").json()
        new_kid = signing.paserk_id(new.public_key())
        assert keys["current"] == new_kid
        assert [k["kid"] for k in keys["keys"]] == [old_secret.kid, new_kid]
        first, second = keys["keys"]
        assert first["endorsed_by"] is None and first["endorsement"] is None
        assert second["endorsed_by"] == first["kid"]
        # An app that trusts only the old key can check the new one.
        trusted = signing.load_public(first["public_key"])
        trusted.verify(
            signing.b64decode(second["endorsement"]),
            signing.endorsement_message(second["public_key"]),
        )
        # New tokens are signed by the new key; old tokens still verify.
        fresh = api.refresh(business["device_id"], business["key"]).json()["token"]
        assert claims_of(fresh)["kid"] == new_kid
        signing.verify_with(fresh, signing.load_public(second["public_key"]))
        assert claims_of(old_token)["kid"] == old_secret.kid


def test_keys_endpoint_with_one_key(api):
    keys = api.client.get("/v1/keys").json()
    assert keys["current"] == signing.current_key().kid
    assert keys["keys"][0]["public_key"].startswith("k4.public.")


# --- HTTP details -------------------------------------------------------------------------


def test_methods_and_bodies(api, db):
    assert api.client.get("/v1/businesses").status_code == 405
    assert api.client.post("/v1/challenge").status_code == 405
    bad = api.client.post("/v1/devices", data="{nope", content_type="application/json")
    assert bad.status_code == 400 and bad.json()["error"] == "bad_request"
    listed = api.client.post("/v1/devices", data="[1]", content_type="application/json")
    assert listed.status_code == 400
    missing = api.client.get("/v1/nothing")
    assert missing.status_code == 404 and missing.json()["error"] == "not_found"


def test_no_cookies_are_set(api, business):
    response = api.as_business("GET", "/v1/members", business["business_number"])
    assert not response.cookies
