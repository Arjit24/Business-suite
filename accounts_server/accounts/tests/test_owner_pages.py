"""The Owner pages (accounts.owner): signing in with the business number, the members page,
the actions, closing, cookies and CSRF."""

import io
import logging
import logging.config
import re
import time
from unittest import mock

import pytest
from django.conf import settings
from django.test import Client

from accounts import numbers, owner, services
from accounts.models import Business, Device, FailedAttempt, Member
from accounts.signing import b64encode

COOKIE = "__Host-orvel-owner"
ADDRESS = "203.0.113.42"


PROOF = bytes(range(32))  # what a browser derives from the password (owner.js)
WRAPPED = bytes(60)  # a wrapped label key, opaque to the server


def with_password(business, proof=PROOF) -> str:
    """Give the business a website password; returns its business ID."""
    found = Business.objects.get(pk=business["business_id"])
    services.set_website_password(found, proof, WRAPPED)
    return found.public_id


def sign_in_form(business, proof=PROOF, **extra) -> dict:
    public_id = Business.objects.get(pk=business["business_id"]).public_id
    return {"business_id": public_id, "proof": b64encode(proof), **extra}


@pytest.fixture
def password(business):
    return with_password(business)


@pytest.fixture
def signed_in(client, business, password):
    response = client.post("/", sign_in_form(business))
    assert response.status_code == 302 and response["Location"] == "/members"
    return client


def add(api, business, role="staff", label=None):
    data = {"role": role, **({"label": label} if label else {})}
    response = api.as_business("POST", "/v1/members", business["business_number"], data)
    assert response.status_code == 201
    return response.json()


# --- Signing in ------------------------------------------------------------------------------


def test_sign_in_page(client, db):
    response = client.get("/")
    page = response.content.decode()
    assert response.status_code == 200
    assert 'name="business_id"' in page and 'name="proof"' in page
    assert "csrfmiddlewaretoken" in page
    # The password field has no name: the browser never posts the password itself.
    assert 'type="password" id="password"' in page and 'name="password"' not in page
    assert 'href="/reset"' in page and 'href="/new"' in page
    assert '<script src="/owner.js" defer></script>' in page
    assert "no-store" in response["Cache-Control"]
    policy = response["Content-Security-Policy"]
    assert "script-src 'self'" in policy and "frame-ancestors 'none'" in policy
    assert "unsafe-eval" not in policy and "nonce" not in policy
    assert response["Referrer-Policy"] == "same-origin"
    assert '<meta name="referrer" content="same-origin">' in page
    csrf = response.cookies["__Host-csrftoken"]
    assert csrf["secure"] and csrf["httponly"] and csrf["samesite"] == "Strict"
    assert COOKIE not in response.cookies


def test_signing_in_sets_a_signed_cookie(client, business, password):
    typed = numbers.display_business_id(password)  # with the dash, as shown
    response = client.post("/", {"business_id": f" {typed} ", "proof": b64encode(PROOF)})
    assert response.status_code == 302 and response["Location"] == "/members"
    cookie = response.cookies[COOKIE]
    assert cookie["secure"] and cookie["httponly"] and cookie["samesite"] == "Strict"
    assert cookie["path"] == "/" and not cookie["domain"]
    assert int(cookie["max-age"]) == settings.ACCOUNTS_OWNER_IDLE_SECONDS
    assert b64encode(PROOF) not in cookie.value
    # Signed in: the sign-in page sends the Owner on.
    assert client.get("/")["Location"] == "/members"


def test_the_server_keeps_only_a_hash_of_the_proof(business, password):
    found = Business.objects.get(pk=business["business_id"])
    assert found.password_hash.startswith("scrypt1$")
    assert b64encode(PROOF) not in found.password_hash and PROOF.hex() not in found.password_hash
    assert services.proof_matches(found.password_hash, PROOF)
    assert not services.proof_matches(found.password_hash, bytes(32))
    # The same proof hashes differently each time (its own salt).
    assert services.hash_proof(PROOF) != services.hash_proof(PROOF)


def test_wrong_ids_and_passwords(client, business, password):
    assert client.post("/", sign_in_form(business, business_id="hello")).status_code == 400
    assert client.post("/", sign_in_form(business, business_id="B" * 10)).status_code == 400
    wrong = client.post("/", sign_in_form(business, proof=bytes(32)))
    assert wrong.status_code == 401 and b"don&#x27;t match" in wrong.content
    # An unknown ID gets the same answer as a wrong password.
    unknown = client.post("/", sign_in_form(business, business_id="0" * 10))
    message = re.search(rb'role="alert">([^<]+)<', wrong.content)[1]
    assert unknown.status_code == 401 and message in unknown.content
    # Without JavaScript there is no proof.
    plain = client.post("/", {"business_id": password, "password": "hunter22hunter"})
    assert plain.status_code == 400 and b"needs JavaScript" in plain.content
    assert COOKIE not in client.cookies or not client.cookies[COOKIE].value
    assert client.get("/members").status_code == 302


def test_no_password_yet(client, business):
    response = client.post("/", sign_in_form(business))
    assert response.status_code == 401 and b"Set one with your business number" in response.content


def test_failed_tries_per_business_id_slow_down(client, api, business, password, settings):
    settings.ACCOUNTS_RATE_LIMITS = {**settings.ACCOUNTS_RATE_LIMITS, "sign_in": (100, 60)}
    for _ in range(settings.ACCOUNTS_FAILURES_BEFORE_DELAY):
        assert client.post("/", sign_in_form(business, proof=bytes(32))).status_code == 401
    blocked = client.post("/", sign_in_form(business))  # even the right password waits
    assert blocked.status_code == 429 and int(blocked["Retry-After"]) > 0
    assert b"Too many wrong tries" in blocked.content
    # Counted under an HMAC of the ID, with nothing about who tried.
    attempt = FailedAttempt.objects.get()
    assert password not in attempt.key_hash and attempt.failures >= 5
    # Another business isn't held up by it.
    other = api.create_business()
    with_password(other)
    assert client.post("/", sign_in_form(other)).status_code == 302


def test_per_address_limit(client, business, password, settings):
    settings.ACCOUNTS_RATE_LIMITS = {**settings.ACCOUNTS_RATE_LIMITS, "sign_in": (2, 60)}
    for _ in range(2):
        client.post("/", sign_in_form(business, proof=bytes(32)))
    response = client.post("/", sign_in_form(business))
    assert response.status_code == 429 and int(response["Retry-After"]) > 0
    # Another address is counted on its own.
    other = Client(REMOTE_ADDR="198.51.100.7")
    assert other.post("/", sign_in_form(business)).status_code == 302


def test_closed_business_cant_sign_in(client, api, business, password):
    api.as_business("POST", "/v1/business/close", business["business_number"])
    response = client.post("/", sign_in_form(business))
    assert response.status_code == 403 and b"closed" in response.content


# --- The cookie ------------------------------------------------------------------------------


def test_pages_need_a_valid_cookie(client, business):
    for path in ("/members", "/close"):
        assert client.get(path)["Location"] == "/"
    client.cookies[COOKIE] = "forged"
    response = client.get("/members")
    assert response["Location"] == "/?signed_out=expired"
    # Signed with the right key but for an id that's not a business.
    from django.core import signing

    client.cookies[COOKIE] = signing.dumps(
        {"b": "not-a-uuid", "t": int(time.time())}, salt=owner.COOKIE_SALT
    )
    assert client.get("/members")["Location"] == "/?signed_out=expired"


def test_idle_and_maximum_time(signed_in, settings):
    later = time.time() + settings.ACCOUNTS_OWNER_IDLE_SECONDS + 5
    with mock.patch("django.core.signing.time.time", return_value=later):
        response = signed_in.get("/members")
    assert response["Location"] == "/?signed_out=expired"
    assert signed_in.cookies[COOKIE].value == ""  # cleared
    page = signed_in.get(response["Location"]).content.decode()
    assert "without using the page" in page


def test_maximum_time_even_when_used(signed_in, settings):
    assert signed_in.get("/members").status_code == 200  # renews the idle time
    later = time.time() + settings.ACCOUNTS_OWNER_MAX_SECONDS + 5
    with (
        mock.patch("accounts.owner.time.time", return_value=later),
        mock.patch("django.core.signing.time.time", return_value=time.time()),
    ):
        assert signed_in.get("/members")["Location"] == "/?signed_out=expired"


def test_sign_out(signed_in):
    response = signed_in.post("/sign-out")
    assert response["Location"] == "/?signed_out=out"
    assert signed_in.cookies[COOKIE].value == ""
    assert signed_in.get("/members").status_code == 302
    assert signed_in.get("/sign-out").status_code == 405


# --- CSRF ------------------------------------------------------------------------------------


def csrf_client(**extra):
    return Client(enforce_csrf_checks=True, **extra)


def token_from(response) -> str:
    return re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', response.content.decode())[1]


def test_sign_in_needs_the_csrf_token(business, password):
    client = csrf_client()
    refused = client.post("/", sign_in_form(business))
    assert refused.status_code == 403 and b"form expired" in refused.content
    assert "Content-Security-Policy" in refused
    token = token_from(client.get("/"))
    response = client.post("/", sign_in_form(business, csrfmiddlewaretoken=token))
    assert response.status_code == 302


def test_actions_need_the_csrf_token(api, business, password):
    staff = add(api, business)
    client = csrf_client()
    token = token_from(client.get("/"))
    client.post("/", sign_in_form(business, csrfmiddlewaretoken=token))
    path = f"/members/{staff['member_id']}"
    for url, data in (
        (f"{path}/role", {"role": "owner"}),
        (f"{path}/revoke", {}),
        (f"{path}/reissue", {}),
        ("/close", {"business_number": business["business_number"]}),
        ("/reset", {"business_number": business["business_number"]}),
        ("/sign-out", {}),
    ):
        assert client.post(url, data).status_code == 403, url
    member = Member.objects.get(pk=staff["member_id"])
    assert member.role == "staff" and member.status == "active"
    assert Business.objects.get().status == "active"
    # With the token from the page, it works.
    page = client.get("/members")
    ok = client.post(f"{path}/role", {"role": "manager", "csrfmiddlewaretoken": token_from(page)})
    assert ok["Location"] == "/members?done=role"


def test_the_api_needs_no_csrf_token(business):
    client = csrf_client()
    response = client.get(
        "/v1/members", headers={"Authorization": f"Business {business['business_number']}"}
    )
    assert response.status_code == 200
    created = client.post("/v1/businesses", "{}", content_type="application/json")
    assert created.status_code == 201
    assert not created.cookies  # the API sets no cookies
    assert csrf_client().post("/new").status_code == 201


# --- The members page ------------------------------------------------------------------------


def test_members_page(signed_in, api, business, password):
    staff = add(api, business, "staff", label="bm9uY2Vub25jZW5vbmNlY2lwaGVydGV4dA")
    enrolled, _key = api.enrol(staff["member_number"])
    api.refresh(business["device_id"], business["key"])
    response = signed_in.get("/members")
    page = response.content.decode()
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    assert response["Referrer-Policy"] == "same-origin"
    # The business ID, and the name and wrapped label key for the browser to open.
    assert numbers.display_business_id(password) in page
    assert f'data-wrapped-key="{b64encode(WRAPPED)}"' in page and "No name set" in page
    # The label as ciphertext for the browser, the last four characters otherwise.
    assert 'data-label="bm9uY2Vub25jZW5vbmNlY2lwaGVydGV4dA"' in page
    assert business["member_number"][-4:] in page and staff["member_number"][-4:] in page
    assert business["member_number"] not in page and staff["member_number"] not in page
    assert "Owner" in page and "Staff" in page
    assert "last checked" in page and "1 computer " in page
    assert f"/devices/{enrolled.json()['device_id']}/remove" in page
    assert "data-unlock hidden" in page
    # Each page renews the cookie.
    assert response.cookies[COOKIE]["max-age"]


def test_only_this_business(signed_in, api, business):
    other = api.create_business()
    other_device, _ = api.enrol(other["member_number"])
    page = signed_in.get("/members").content.decode()
    assert other["member_id"] not in page
    revoke = signed_in.post(f"/members/{other['member_id']}/revoke")
    assert revoke["Location"] == "/members?error=not_found"
    remove = signed_in.post(f"/devices/{other_device.json()['device_id']}/remove")
    assert remove["Location"] == "/members?error=not_found"
    reissue = signed_in.post(f"/members/{other['member_id']}/reissue")
    assert reissue["Location"] == "/members?error=not_found"
    assert Member.objects.get(pk=other["member_id"]).status == "active"
    assert Device.objects.get(pk=other_device.json()["device_id"]).status == "active"


# --- Actions ---------------------------------------------------------------------------------


def test_change_role(signed_in, api, business):
    staff = add(api, business)
    path = f"/members/{staff['member_id']}/role"
    assert signed_in.post(path, {"role": "manager"})["Location"] == "/members?done=role"
    assert Member.objects.get(pk=staff["member_id"]).role == "manager"
    assert signed_in.post(path, {"role": "boss"})["Location"] == "/members?error=bad_request"
    assert "Role changed." in signed_in.get("/members?done=role").content.decode()


def test_last_owner(signed_in, business):
    path = f"/members/{business['member_id']}"
    for url, data in ((f"{path}/role", {"role": "staff"}), (f"{path}/revoke", {})):
        response = signed_in.post(url, data)
        assert response["Location"] == "/members?error=last_owner"
    owner_row = Member.objects.get(pk=business["member_id"])
    assert owner_row.role == "owner" and owner_row.status == "active"
    page = signed_in.get("/members?error=last_owner").content.decode()
    assert "at least one active Owner" in page


def test_revoke(signed_in, api, business):
    staff = add(api, business)
    enrolled, key = api.enrol(staff["member_number"])
    response = signed_in.post(f"/members/{staff['member_id']}/revoke")
    assert response["Location"] == "/members?done=revoked"
    assert Member.objects.get(pk=staff["member_id"]).status == "revoked"
    refreshed = api.refresh(enrolled.json()["device_id"], key)
    assert refreshed.status_code == 403 and refreshed.json()["error"] == "revoked"


def test_reissue_shows_the_new_number_once(signed_in, api, business):
    staff = add(api, business)
    old_device, old_key = api.enrol(staff["member_number"])
    response = signed_in.post(f"/members/{staff['member_id']}/reissue")
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    shown = r'<code id="member-number">([0-9A-Z-]+)</code>'
    number = re.search(shown, response.content.decode())[1]
    assert number.replace("-", "") != staff["member_number"]
    # The new number works, the old one and its devices don't.
    assert api.enrol(number)[0].status_code == 201
    assert api.enrol(staff["member_number"])[0].status_code == 401
    assert api.refresh(old_device.json()["device_id"], old_key).status_code == 403
    # Not shown again.
    assert number not in signed_in.get("/members").content.decode()
    assert signed_in.get(f"/members/{staff['member_id']}/reissue").status_code == 405


def test_reissue_switches_a_revoked_member_back_on(signed_in, api, business):
    staff = add(api, business)
    signed_in.post(f"/members/{staff['member_id']}/revoke")
    assert "switches back on" in signed_in.get("/members").content.decode()
    signed_in.post(f"/members/{staff['member_id']}/reissue")
    assert Member.objects.get(pk=staff["member_id"]).status == "active"


def test_remove_a_device(signed_in, api, business):
    response = signed_in.post(f"/devices/{business['device_id']}/remove")
    assert response["Location"] == "/members?done=device"
    assert Device.objects.get(pk=business["device_id"]).status == "revoked"
    assert api.refresh(business["device_id"], business["key"]).status_code == 403
    assert "Removed" in signed_in.get("/members").content.decode()


# --- Closing ---------------------------------------------------------------------------------


def test_close_needs_the_number_again(signed_in, api, business):
    page = signed_in.get("/close")
    shown = numbers.display_business_id(Business.objects.get().public_id)
    assert page.status_code == 200 and shown in page.content.decode()
    other = api.create_business()
    for typed in ("", "nonsense", other["business_number"]):
        response = signed_in.post("/close", {"business_number": typed})
        assert response.status_code == 400 and b"Nothing was closed" in response.content
    assert Business.objects.get(pk=business["business_id"]).status == "active"


def test_closing_signs_out_and_revokes_everything(signed_in, api, business):
    staff = add(api, business)
    response = signed_in.post("/close", {"business_number": business["business_number"]})
    assert response.status_code == 200 and b"The account is closed" in response.content
    assert "data-forget-key" in response.content.decode()
    assert signed_in.cookies[COOKIE].value == ""
    assert Business.objects.get(pk=business["business_id"]).status == "closed"
    assert api.refresh(business["device_id"], business["key"]).json()["error"] == "revoked"
    assert api.enrol(staff["member_number"])[0].json()["error"] == "revoked"


def test_a_closed_business_signs_out_open_pages(signed_in, api, business):
    api.as_business("POST", "/v1/business/close", business["business_number"])
    response = signed_in.get("/members")
    assert response["Location"] == "/?signed_out=closed"
    assert "This account is closed." in signed_in.get(response["Location"]).content.decode()


# --- The script, other pages and privacy -----------------------------------------------------


def test_the_script_is_served_here(client, db):
    response = client.get("/owner.js")
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/javascript")
    assert b"orvel label v1" in response.content
    assert b"http" not in response.content  # loads nothing from anywhere


def test_unknown_pages_are_html_and_the_api_stays_json(client, db):
    page = client.get("/nothing-here")
    assert page.status_code == 404 and b"No such page" in page.content
    assert client.get("/v1/nothing").json()["error"] == "not_found"


@pytest.fixture
def captured():
    logging.config.dictConfig(settings.LOGGING)
    stream = io.StringIO()
    handler = logging.getLogger().handlers[0]
    old = handler.setStream(stream)
    yield stream
    handler.setStream(old)


def test_pages_log_no_address_or_number(captured, business, password, monkeypatch, settings):
    settings.DEBUG = False
    client = Client(REMOTE_ADDR=ADDRESS, HTTP_CF_CONNECTING_IP=ADDRESS)
    client.raise_request_exception = False
    client.post("/reset", {"business_number": "B" + "3" * 19})  # a wrong try
    client.post("/", sign_in_form(business, proof=bytes(32)))  # and a wrong password
    client.post("/", sign_in_form(business))

    def explode(*args, **kwargs):
        raise RuntimeError(f"unexpected near {ADDRESS}")

    monkeypatch.setattr(owner, "_member_row", explode)
    assert client.get("/members").status_code == 500
    output = captured.getvalue()
    assert "unexpected" in output
    assert ADDRESS not in output and business["business_number"] not in output
    assert "B3333" not in output and b64encode(PROOF) not in output
    stored = " ".join(
        str(value)
        for model in (FailedAttempt, Business, Member, Device)
        for row in model.objects.values()
        for value in row.values()
    )
    assert ADDRESS not in stored
