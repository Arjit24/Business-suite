"""Orvel account tokens (core.account_tokens): PASETO v4.public, key rotation."""

from datetime import UTC, datetime

import pytest

from core import account_tokens
from core.testing import FakeAccountsServer

# Made by the accounts server's own code (accounts_server/accounts/signing.py,
# PR #28) with two fixed keys: the second endorsed by the first, and signing
# the token. If these stop verifying, the app and the server disagree.
SERVER_FIRST_KEY = "k4.public.A6EHv_POEL4dcN0Y50vAmWfk1jCbpQ1fHdyGZBJVMbg"
SERVER_KEYS = [
    {
        "kid": "k4.pid.aFyPJn8JR0dpgdue6cBXcpbaztu3TwZXLnZuye0dXYtz",
        "public_key": SERVER_FIRST_KEY,
        "endorsed_by": None,
        "endorsement": None,
    },
    {
        "kid": "k4.pid.H2ni_Jjs80_GOq84A_mx0fjYp0Vb7TkKVoh6gn4G8Y4I",
        "public_key": "k4.public.Kay64UG8yvCyLhqU000LxzYeUm0L_hLIl5S8kyKWbdc",
        "endorsed_by": "k4.pid.aFyPJn8JR0dpgdue6cBXcpbaztu3TwZXLnZuye0dXYtz",
        "endorsement": (
            "OiZpgSFinre6DZJSnZ7AS5C9DH0e58YeDBS_fdjavPrnMLAaraj-sxjazGhj-xK_zVaeSzmK5yaa6b-s1EDoBQ"
        ),
    },
]
SERVER_TOKEN = (
    "v4.public.eyJidXNpbmVzc19pZCI6ImItMSIsImRldmljZV9pZCI6ImQtMSIsImlhdCI6IjIwMjYtMTItMDVUMTA6MD"
    "A6MDArMDA6MDAiLCJraWQiOiJrNC5waWQuSDJuaV9KanM4MF9HT3E4NEFfbXgwZmpZcDBWYjdUa0tWb2g2Z240RzhZNE"
    "kiLCJtZW1iZXJfaWQiOiJtLTEiLCJyZWFkX29ubHlfYWZ0ZXIiOiIyMDI2LTEyLTE5VDEwOjAwOjAwKzAwOjAwIiwicm"
    "9sZSI6Im1hbmFnZXIiLCJzdGF0dXMiOiJhY3RpdmUiLCJzeW5jX2J5IjoiMjAyNi0xMi0wN1QxMDowMDowMCswMDowMC"
    "J92_YUvee8urbrhwqMsTByYvdefWJJcXcnoP8OpG6eHBCExqA6WjBeyhcZuXT1hWLfsOq4ttuix0JA-urgiGsFDw.eyJr"
    "aWQiOiJrNC5waWQuSDJuaV9KanM4MF9HT3E4NEFfbXgwZmpZcDBWYjdUa0tWb2g2Z240RzhZNEkifQ"
)


def test_a_token_from_the_real_server():
    first = account_tokens.parse_public_key(SERVER_FIRST_KEY)
    trusted = {account_tokens.paserk_id(first): first}
    assert set(trusted) == {SERVER_KEYS[0]["kid"]}  # the same PASERK ids
    with pytest.raises(account_tokens.BadToken):
        account_tokens.verify(SERVER_TOKEN, trusted)  # signed by the newer key
    trusted |= account_tokens.accept_new_keys(SERVER_KEYS, trusted)
    token = account_tokens.verify(SERVER_TOKEN, trusted)
    assert (token.business_id, token.member_id, token.device_id, token.role) == (
        "b-1",
        "m-1",
        "d-1",
        "manager",
    )
    assert token.issued_at == datetime(2026, 12, 5, 10, tzinfo=UTC)
    assert token.read_only_after == datetime(2026, 12, 19, 10, tzinfo=UTC)


def _key():
    private, public = account_tokens.new_device_key()
    return private, public, account_tokens.paserk_id(public)


def claims(kid, **more):
    return {
        "business_id": "b1",
        "member_id": "m1",
        "device_id": "d1",
        "role": "manager",
        "iat": "2026-12-01T09:00:00+00:00",
        "sync_by": "2026-12-03T09:00:00+00:00",
        "read_only_after": "2026-12-15T09:00:00Z",
        "kid": kid,
        **more,
    }


def test_token_round_trip():
    private, public, kid = _key()
    token = account_tokens.verify(account_tokens.sign(private, claims(kid), kid), {kid: public})
    assert (token.business_id, token.member_id, token.device_id, token.role) == (
        "b1",
        "m1",
        "d1",
        "manager",
    )
    assert token.read_only_after == datetime(2026, 12, 15, 9, tzinfo=UTC)
    assert token.status == "active"


def test_token_refused_when_changed_or_unknown():
    private, public, kid = _key()
    _other, other_public, other_kid = _key()
    raw = account_tokens.sign(private, claims(kid), kid)
    with pytest.raises(account_tokens.BadToken):
        account_tokens.verify(raw, {kid: other_public})
    with pytest.raises(account_tokens.BadToken):
        account_tokens.verify(raw, {other_kid: public})
    head, body, footer = raw.rsplit(".", 2)
    flipped = account_tokens.b64d(body)
    flipped = bytes([flipped[0] ^ 1]) + flipped[1:]
    with pytest.raises(account_tokens.BadToken):
        account_tokens.verify(f"{head}.{account_tokens.b64e(flipped)}.{footer}", {kid: public})
    with pytest.raises(account_tokens.BadToken):
        account_tokens.verify(f"{head}.{body}", {kid: public})  # no footer
    for bad in (
        claims(kid, role="admin"),
        claims(kid, iat="yesterday"),
        claims(kid, iat="2026-12-01T09:00"),
        claims(other_kid),  # the claims' key id must match the footer
        claims(kid, bid="b1", business_id=None),
    ):
        with pytest.raises(account_tokens.BadToken):
            account_tokens.verify(account_tokens.sign(private, bad, kid), {kid: public})


def test_key_rotation_chain():
    server = FakeAccountsServer()
    first = {server.keys[0]["kid"]: account_tokens.parse_public_key(server.keys[0]["public_key"])}
    second, third = server.rotate(), server.rotate()
    new = account_tokens.accept_new_keys(list(reversed(server.keys)), first)
    assert set(new) == {second, third}
    # Endorsed by an unknown key, with a wrong endorsement, or claiming another id: not trusted.
    forged = dict(server.keys[1], endorsement=server.keys[2]["endorsement"])
    assert account_tokens.accept_new_keys([forged], first) == {}
    assert account_tokens.accept_new_keys(server.keys[2:], first) == {}
    renamed = dict(server.keys[1], kid=third)
    assert account_tokens.accept_new_keys([renamed], first) == {}


def test_shipped_keys_are_named_by_their_paserk_id(tmp_path):
    (tmp_path / "orvel.pub").write_text(SERVER_FIRST_KEY + "\n", encoding="utf-8")
    (tmp_path / "junk.pub").write_text("not a key\n", encoding="utf-8")
    assert list(account_tokens.load_folder(tmp_path)) == [SERVER_KEYS[0]["kid"]]


def test_shipped_production_key():
    """The key that ships with the app parses and is named by its PASERK id."""
    keys = account_tokens.load_folder(account_tokens.bundled_dir())
    assert list(keys) == ["k4.pid.yHg1XMRVzYEF8KkqpOT6GQ5EibgoQ5Uzi77eCVJ4hB2-"]
