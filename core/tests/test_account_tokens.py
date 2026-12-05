"""Orvel account tokens (core.account_tokens): PASETO v4.public, key rotation."""

from datetime import UTC, datetime

import pytest

from core import account_tokens
from core.testing import FakeAccountsServer


def claims(**more):
    return {
        "bid": "b1",
        "mid": "m1",
        "did": "d1",
        "role": "manager",
        "iat": "2026-12-01T09:00:00Z",
        "sync_by": "2026-12-03T09:00:00Z",
        "read_only_after": "2026-12-15T09:00:00Z",
        **more,
    }


def test_token_round_trip():
    private, public = account_tokens.new_device_key()
    token = account_tokens.verify(account_tokens.sign(private, claims(), "k1"), {"k1": public})
    assert (token.business_id, token.member_id, token.device_id, token.role) == (
        "b1",
        "m1",
        "d1",
        "manager",
    )
    assert token.read_only_after == datetime(2026, 12, 15, 9, tzinfo=UTC)
    assert token.status == "active"


def test_token_refused_when_changed_or_unknown():
    private, public = account_tokens.new_device_key()
    _other, other_public = account_tokens.new_device_key()
    raw = account_tokens.sign(private, claims(), "k1")
    with pytest.raises(account_tokens.BadToken):
        account_tokens.verify(raw, {"k1": other_public})
    with pytest.raises(account_tokens.BadToken):
        account_tokens.verify(raw, {"k2": public})
    head, body, footer = raw.rsplit(".", 2)
    flipped = account_tokens.b64d(body)
    flipped = bytes([flipped[0] ^ 1]) + flipped[1:]
    with pytest.raises(account_tokens.BadToken):
        account_tokens.verify(f"{head}.{account_tokens.b64e(flipped)}.{footer}", {"k1": public})
    with pytest.raises(account_tokens.BadToken):
        account_tokens.verify(f"{head}.{body}", {"k1": public})  # no footer
    for bad in (claims(role="admin"), claims(iat="yesterday"), claims(iat="2026-12-01T09:00")):
        with pytest.raises(account_tokens.BadToken):
            account_tokens.verify(account_tokens.sign(private, bad, "k1"), {"k1": public})


def test_key_rotation_chain():
    server = FakeAccountsServer()
    first = {server.keys[0]["kid"]: account_tokens.b64d(server.keys[0]["public_key"])}
    server.rotate()
    server.rotate()
    new = account_tokens.accept_new_keys(list(reversed(server.keys)), first)
    assert set(new) == {"test-2", "test-3"}
    # A key signed by an unknown key, or with a bad signature, is not trusted.
    forged = dict(server.keys[1], signature=server.keys[2]["signature"])
    assert account_tokens.accept_new_keys([forged], first) == {}
    assert account_tokens.accept_new_keys(server.keys[2:], first) == {}
