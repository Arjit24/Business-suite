"""The website password (docs/PHASE8_ACCOUNTS.md, step 5b): setting it with the business
number or from the app, what the server keeps, earlier sign-ins ending, and the browser's
derivation matching the scheme written down (which the app's core/orvel_website.py follows)."""

import hashlib
import json
import re
import shutil
import subprocess
import time
import unicodedata
from unittest import mock

import pytest

from accounts import numbers, owner
from accounts.models import Business
from accounts.signing import b64decode, b64encode

from .test_owner_pages import COOKIE, PROOF, WRAPPED, sign_in_form, with_password

SALT = "orvel website v1\n"
ROUNDS = 600_000
LABEL = b64encode(bytes(range(40)))  # an encrypted name, opaque to the server


def derive(password: str, business_id: str) -> tuple[bytes, bytes]:
    """The scheme in the plan: (wrap key, proof)."""
    bits = hashlib.pbkdf2_hmac(
        "sha256",
        unicodedata.normalize("NFC", password).encode(),
        (SALT + business_id).encode(),
        ROUNDS,
        64,
    )
    return bits[:32], bits[32:]


def ticket_from(response) -> str:
    return re.search(r'name="ticket" value="([^"]+)"', response.content.decode())[1]


def new_password(client, ticket, proof=PROOF, label=LABEL):
    data = {"ticket": ticket, "proof": b64encode(proof), "wrapped_key": b64encode(WRAPPED)}
    return client.post("/reset/password", {**data, "label": label})


# --- Setting it with the business number ---------------------------------------------------


def test_reset_with_the_business_number(client, business):
    page = client.get("/reset")
    assert page.status_code == 200 and 'name="business_number"' in page.content.decode()
    assert "script-src 'self'" in page["Content-Security-Policy"]
    typed = business["business_number"].lower().replace("-", " ")
    step_two = client.post("/reset", {"business_number": typed})
    found = Business.objects.get()
    text = step_two.content.decode()
    assert step_two.status_code == 200 and "no-store" in step_two["Cache-Control"]
    assert numbers.display_business_id(found.public_id) in text
    assert f'data-business-id="{found.public_id}"' in text
    assert 'type="password" id="new-password"' in text and 'name="password"' not in text
    assert business["business_number"] not in text  # the number isn't echoed back

    done = new_password(client, ticket_from(step_two))
    assert done.status_code == 302 and done["Location"] == "/members?done=password"
    assert done.cookies[COOKIE].value  # signed in at once
    found.refresh_from_db()
    assert bytes(found.label) == b64decode(LABEL)
    assert bytes(found.label_key_wrapped) == WRAPPED
    assert found.password_hash and found.password_set_at
    members = client.get(done["Location"]).content.decode()
    assert "Website password saved." in members and f'data-name="{LABEL}"' in members
    # The new password opens the pages from another browser.
    from django.test import Client

    assert Client().post("/", sign_in_form(business)).status_code == 302


def test_wrong_business_numbers(client, business):
    assert client.post("/reset", {"business_number": "nonsense"}).status_code == 400
    unknown = client.post("/reset", {"business_number": "B" + "0" * 19})
    assert unknown.status_code == 401 and b"No account has that" in unknown.content
    member = client.post("/reset", {"business_number": business["member_number"]})
    assert member.status_code == 400 and 'name="ticket"' not in member.content.decode()


def test_the_ticket_is_needed_and_expires(client, business):
    assert new_password(client, "forged").status_code == 400
    ticket = ticket_from(client.post("/reset", {"business_number": business["business_number"]}))
    later = time.time() + owner.RESET_SECONDS + 5
    with mock.patch("django.core.signing.time.time", return_value=later):
        expired = new_password(client, ticket)
    assert expired.status_code == 400 and b"expired" in expired.content
    assert not Business.objects.get().password_hash


def test_bad_values_save_nothing(client, business):
    ticket = ticket_from(client.post("/reset", {"business_number": business["business_number"]}))
    for proof in (b"", bytes(31), bytes(33)):
        assert new_password(client, ticket, proof=proof).status_code == 400
    too_long = b64encode(bytes(2000))
    assert new_password(client, ticket, label=too_long).status_code == 400
    assert not Business.objects.get().password_hash


def test_an_empty_name_clears_it(client, business):
    ticket = ticket_from(client.post("/reset", {"business_number": business["business_number"]}))
    new_password(client, ticket)
    new_password(client, ticket, label="")
    assert Business.objects.get().label is None


def test_a_new_password_ends_earlier_sign_ins(client, business):
    with_password(business)
    assert client.post("/", sign_in_form(business)).status_code == 302
    assert client.get("/members").status_code == 200
    # Elsewhere, a second later, someone resets the password with the business number.
    with mock.patch("django.utils.timezone.now") as now:
        from datetime import UTC, datetime

        now.return_value = datetime.fromtimestamp(time.time() + 2, UTC)
        with_password(business, proof=bytes(32))
    response = client.get("/members")
    assert response["Location"] == "/?signed_out=expired"
    # The old password doesn't open the pages any more; the new one does.
    assert client.post("/", sign_in_form(business)).status_code == 401


def test_a_closed_business_cant_set_one(client, api, business):
    ticket = ticket_from(client.post("/reset", {"business_number": business["business_number"]}))
    api.as_business("POST", "/v1/business/close", business["business_number"])
    response = new_password(client, ticket)
    assert response.status_code == 403 and b"closed" in response.content
    found = Business.objects.get()
    assert found.label is None and found.label_key_wrapped is None


def test_a_new_account_can_set_one_at_once(client, db):
    created = client.post("/new")  # Turnstile is off in test settings
    response = new_password(client, ticket_from(created))
    assert response["Location"] == "/members?done=password"


# --- The API, for the app ------------------------------------------------------------------


def website_body(proof=PROOF, **extra):
    return {"proof": b64encode(proof), "wrapped_key": b64encode(WRAPPED), **extra}


def test_the_app_sets_it_by_device_or_business_number(api, business, client):
    response = api.as_device(
        "PUT", "/v1/business/website", business["device_id"], business["key"], website_body()
    )
    found = Business.objects.get()
    assert response.status_code == 200
    assert response.json() == {"business_id": str(found.id), "public_id": found.public_id}
    assert found.label is None  # no name given: none kept
    assert client.post("/", sign_in_form(business)).status_code == 302

    by_number = api.as_business(
        "PUT",
        "/v1/business/website",
        business["business_number"],
        website_body(bytes(32), label=LABEL),
    )
    assert by_number.status_code == 200
    found.refresh_from_db()
    assert bytes(found.label) == b64decode(LABEL)


def test_the_api_checks_sizes_and_owners(api, business):
    path = "/v1/business/website"
    number = business["business_number"]
    for body in (
        {},
        website_body(bytes(31)),
        {"proof": b64encode(PROOF), "wrapped_key": b64encode(bytes(59))},
        website_body(label=b64encode(bytes(2000))),
    ):
        assert api.as_business("PUT", path, number, body).status_code == 400
    assert api.call("PUT", path, website_body()).status_code == 401
    staff = api.as_business("POST", "/v1/members", number, {"role": "staff"}).json()
    enrolled, key = api.enrol(staff["member_number"])
    refused = api.as_device("PUT", path, enrolled.json()["device_id"], key, website_body())
    assert refused.status_code == 403
    assert not Business.objects.get().password_hash


def test_new_businesses_and_member_lists_carry_the_business_id(api, business):
    found = Business.objects.get()
    assert business["public_id"] == found.public_id
    assert len(found.public_id) == 10 and found.public_id.isdigit()
    listed = api.as_business("GET", "/v1/members", business["business_number"]).json()
    assert listed["public_id"] == found.public_id


def test_business_ids_are_typed_forgivingly():
    assert numbers.normalise_business_id(" 48210-93756 ") == "4821093756"
    assert numbers.display_business_id("4821093756") == "48210-93756"
    for bad in ("", "482109375", "48210937567", "4821O93756", "４８２１０９３７５６", None):
        with pytest.raises(numbers.BadNumber):
            numbers.normalise_business_id(bad)


# --- The browser's side --------------------------------------------------------------------

NODE_CHECK = r"""
const labels = require(process.argv[1]);
(async () => {
  const keys = await labels.websiteKeys("Café secret 1", "48210-93756");
  const labelKey = labels.b64urlEncode(new Uint8Array(32).map((_, i) => i));
  const wrapped = await labels.wrapLabelKey(keys.wrapKey, labelKey);
  const name = await labels.encrypt(labelKey, "Riverside Tea Co.");
  let wrong = "opened";
  try { await labels.unwrapLabelKey(keys.proof, wrapped); } catch (error) { wrong = "refused"; }
  console.log(JSON.stringify({
    keys, wrapped, name,
    unwrapped: await labels.unwrapLabelKey(keys.wrapKey, wrapped),
    name_back: await labels.decrypt(labelKey, name),
    wrong,
  }));
})().catch((error) => { console.error(error); process.exit(1); });
"""


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js (CI runners have it)")
def test_the_browser_derives_and_wraps_as_written():
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    result = subprocess.run(  # noqa: S603 - fixed arguments
        [shutil.which("node"), "-e", NODE_CHECK, str(owner.SCRIPT)],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    out = json.loads(result.stdout)
    # NFC: "e" + combining accent is the same password as "é".
    wrap_key, proof = derive("Café secret 1", "4821093756")
    assert out["keys"] == {"wrapKey": b64encode(wrap_key), "proof": b64encode(proof)}
    raw = b64decode(out["wrapped"])
    assert len(raw) == 60
    assert AESGCM(wrap_key).decrypt(raw[:12], raw[12:], b"orvel label key v1") == bytes(range(32))
    assert out["unwrapped"] == b64encode(bytes(range(32)))
    assert out["name_back"] == "Riverside Tea Co." and out["wrong"] == "refused"
    name = b64decode(out["name"])
    assert AESGCM(bytes(range(32))).decrypt(name[:12], name[12:], None) == b"Riverside Tea Co."
