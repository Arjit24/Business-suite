"""The Owner pages' website password, set from the app (Phase 8 step 5b,
core.orvel_website), against the fake accounts server. The scheme must match the
browser's (accounts_server/accounts/tests/test_website_password.py checks owner.js)."""

# ruff: noqa: F811 - the fixtures come from test_orvel_members

import hashlib

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from django.urls import reverse

from core import account_tokens, orvel_members, orvel_website
from core.models import AuditEntry
from core.tests.test_orvel_members import (  # noqa: F401 - fixtures
    PASSWORD,
    business,
    keep,
    make_user,
    now,
    owner,
    server,
    sign_in,
)

pytestmark = [pytest.mark.django_db, pytest.mark.database_owner]
WEBSITE_PASSWORD = "tea leaves at dawn"


def save(client, password=WEBSITE_PASSWORD, again=None, name="Leaf & Co"):
    return client.post(
        reverse("orvel_website_password"),
        {"name": name, "password1": password, "password2": again or password},
    )


def test_the_scheme_matches_the_plan():
    wrap_key, proof = orvel_website.derive("Café secret 1", "4821093756")
    bits = hashlib.pbkdf2_hmac(
        "sha256", "Café secret 1".encode(), b"orvel website v1\n4821093756", 600_000, 64
    )
    assert (wrap_key, proof) == (bits[:32], bits[32:])
    wrapped = account_tokens.b64d(orvel_website.wrap(wrap_key, bytes(range(32))))
    assert len(wrapped) == 60
    opened = AESGCM(wrap_key).decrypt(wrapped[:12], wrapped[12:], b"orvel label key v1")
    assert opened == bytes(range(32))
    assert orvel_website.display_id("4821093756") == "48210-93756"


def test_needs_the_business_number_kept_here(client, server, business, owner):
    page = client.get(reverse("orvel_website_password"))
    assert page.status_code == 200
    assert "Keep the business number on this computer first" in page.content.decode()
    assert save(client).status_code == 200
    assert business not in server.websites


def test_owner_sets_the_website_password(client, server, business, owner):
    keep(client, server, business)
    page = client.get(reverse("orvel_website_password")).content.decode()
    assert 'value="Leaf &amp; Co"' in page  # the business name, ready to send
    response = save(client)
    assert response.url == reverse("users")
    sent = server.websites[business]
    public_id = server.public_ids[business]
    wrap_key, proof = orvel_website.derive(WEBSITE_PASSWORD, public_id)
    assert sent["proof"] == account_tokens.b64e(proof)
    # The label key, wrapped so the website can open names after signing in.
    number = server.business_number(business)
    wrapped = account_tokens.b64d(sent["wrapped_key"])
    label_key = AESGCM(wrap_key).decrypt(wrapped[:12], wrapped[12:], b"orvel label key v1")
    assert label_key == orvel_members.label_key(number)
    assert orvel_members.decrypt_label(number, sent["label"]) == "Leaf & Co"
    # Nothing in the clear: not the password, the name or the business number.
    text = str(sent)
    assert WEBSITE_PASSWORD not in text and "Leaf" not in text and number not in text
    shown = client.get(response.url).content.decode()
    assert f"{public_id[:5]}-{public_id[5:]}" in shown
    assert AuditEntry.objects.filter(object_type="orvel_website").exists()


def test_checks_the_password_and_the_server(client, server, business, owner):
    keep(client, server, business)
    assert "at least 10" in save(client, "short").content.decode()
    assert "aren&#x27;t the same" in save(client, again="something else").content.decode()
    server.down = True
    refused = save(client)
    assert refused.status_code == 200 and business not in server.websites


def test_only_owners(client, server, business, owner):
    client.logout()
    staff = make_user("sam")
    sign_in(client, staff)
    number = server.add_member(business, "staff")
    client.post(reverse("account_member"), {"member_number": number})
    assert client.get(reverse("orvel_website_password")).status_code == 403
