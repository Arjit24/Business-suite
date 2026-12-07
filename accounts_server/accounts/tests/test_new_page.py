"""/new: the page that creates an Orvel account behind Turnstile (accounts.pages)."""

import re
from unittest import mock

import pytest
from django.core.checks import run_checks
from django.test import override_settings

from accounts import numbers, turnstile
from accounts.models import Business, Member

pytestmark = pytest.mark.django_db

TURNSTILE_ON = {
    "ACCOUNTS_TURNSTILE_REQUIRED": True,
    "ACCOUNTS_TURNSTILE_SECRET": "secret-key",
    "ACCOUNTS_TURNSTILE_SITE_KEY": "site-key-123",
}


def shown_numbers(response) -> list[str]:
    return re.findall(r"<code id=\"[a-z-]+\">([0-9A-Z-]+)</code>", response.content.decode())


def test_the_form(client):
    with override_settings(**TURNSTILE_ON):
        response = client.get("/new")
    page = response.content.decode()
    assert response.status_code == 200
    assert 'data-sitekey="site-key-123"' in page
    assert "https://challenges.cloudflare.com/turnstile/v0/api.js" in page
    assert "no-store" in response["Cache-Control"]
    policy = response["Content-Security-Policy"]
    assert "frame-ancestors 'none'" in policy and "https://challenges.cloudflare.com" in policy
    assert not response.cookies


def test_creating_an_account_shows_both_numbers_once(client):
    ok = b'{"success": true}'
    with (
        override_settings(**TURNSTILE_ON),
        mock.patch.object(turnstile, "_post", return_value=ok) as post,
    ):
        response = client.post("/new", {"cf-turnstile-response": "token-from-widget"})
    assert response.status_code == 201
    assert "no-store" in response["Cache-Control"]
    sent = post.call_args.args[1].decode()
    assert "response=token-from-widget" in sent and "remoteip" not in sent
    business_number, member_number = shown_numbers(response)
    assert business_number.startswith("B") and member_number.startswith("M")
    assert len(business_number.replace("-", "")) == 20
    # The numbers work: they are the stored business and its Owner, kept only as HMACs.
    business = Business.objects.get()
    assert business.number_hash == numbers.number_hash(business_number.replace("-", ""))
    owner = Member.objects.get()
    assert owner.business == business and owner.role == Member.Role.OWNER
    assert owner.number_tail == member_number[-4:]
    # The only script is /owner.js (copy, print, the password form); no inline script.
    page = response.content.decode()
    assert '<script src="/owner.js" defer></script>' in page and "<script nonce" not in page
    assert "script-src 'self'" in response["Content-Security-Policy"]
    # The form for a website password comes with a ticket and the business ID.
    assert 'action="/reset/password"' in page and 'data-number-from="business-number"' in page
    assert f'data-business-id="{business.public_id}"' in page and 'name="ticket"' in page
    assert response["Referrer-Policy"] == "same-origin"


def test_member_number_enrols_a_device(client, api):
    response = client.post("/new")  # Turnstile is off in test settings
    _business_number, member_number = shown_numbers(response)
    enrolled, _key = api.enrol(member_number)
    assert enrolled.status_code == 201 and enrolled.json()["role"] == "owner"


def test_failed_spam_check_makes_nothing(client):
    with override_settings(**TURNSTILE_ON):
        with mock.patch.object(turnstile, "_post", return_value=b'{"success": false}'):
            response = client.post("/new", {"cf-turnstile-response": "bad"})
        missing = client.post("/new")
    assert response.status_code == 403 and b"spam check" in response.content
    assert missing.status_code == 403
    assert not Business.objects.exists()


def test_rate_limited(client, settings):
    settings.ACCOUNTS_RATE_LIMITS = {**settings.ACCOUNTS_RATE_LIMITS, "create_business": (2, 3600)}
    assert client.post("/new").status_code == 201
    assert client.post("/new").status_code == 201
    response = client.post("/new")
    assert response.status_code == 429 and int(response["Retry-After"]) > 0
    assert b"Too many new accounts" in response.content
    assert Business.objects.count() == 2


def test_other_methods(client):
    response = client.put("/new")
    assert response.status_code == 405 and response["Allow"] == "GET, POST"


def test_check_needs_both_turnstile_keys():
    with override_settings(**{**TURNSTILE_ON, "ACCOUNTS_TURNSTILE_SITE_KEY": ""}):
        errors = [e for e in run_checks() if e.id == "accounts.E003"]
    assert [e.msg for e in errors] == [
        "Set ACCOUNTS_TURNSTILE_SITE_KEY (or ACCOUNTS_TURNSTILE_REQUIRED=0)."
    ]
    with override_settings(**TURNSTILE_ON):
        assert not [e for e in run_checks() if e.id == "accounts.E003"]
