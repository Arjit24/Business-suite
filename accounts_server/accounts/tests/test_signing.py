import json

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.core.exceptions import ImproperlyConfigured
from django.test import override_settings

from accounts import signing

# From https://github.com/paseto-standard/test-vectors (v4.json and PASERK/k4.pid.json).
SEED = "b4cbfb43df4ce210727d953e4a713307fa19bb7d9f85041438d9e11b942a3774"
PAYLOAD = b'{"data":"this is a signed message","exp":"2022-01-01T00:00:00+00:00"}'
VECTOR_4_S_1 = (
    "v4.public.eyJkYXRhIjoidGhpcyBpcyBhIHNpZ25lZCBtZXNzYWdlIiwiZXhwIjoiMjAyMi0wMS0wMVQwMDowMDow"
    "MCswMDowMCJ9bg_XBBzds8lTZShVlwwKSgeKpLT3yukTw6JUz3W4h_ExsQV-P0V54zemZDcAxFaSeef1QlXEFtkqxT1"
    "ciiQEDA"
)
FOOTER_4_S_2 = b'{"kid":"zVhMiPBP9fRf2snEcT7gFTioeA9COcNy9DfgL1W60haN"}'
VECTOR_4_S_2 = (
    "v4.public.eyJkYXRhIjoidGhpcyBpcyBhIHNpZ25lZCBtZXNzYWdlIiwiZXhwIjoiMjAyMi0wMS0wMVQwMDowMDow"
    "MCswMDowMCJ9v3Jt8mx_TdM2ceTGoqwrh4yDFn0XsHvvV_D0DtwQxVrJEBMl0F2caAdgnpKlt4p7xBnx1HcO-SPo8FP"
    "p214HDw.eyJraWQiOiJ6VmhNaVBCUDlmUmYyc25FY1Q3Z0ZUaW9lQTlDT2NOeTlEZmdMMVc2MGhhTiJ9"
)


def vector_key():
    return Ed25519PrivateKey.from_private_bytes(bytes.fromhex(SEED))


def sign_raw(key, message, footer=b""):
    signature = key.sign(signing.pae(signing.HEADER, message, footer, b""))
    token = (signing.HEADER + signing.b64encode(message + signature).encode()).decode()
    return token + ("." + signing.b64encode(footer) if footer else "")


@pytest.mark.parametrize(("footer", "token"), [(b"", VECTOR_4_S_1), (FOOTER_4_S_2, VECTOR_4_S_2)])
def test_paseto_v4_public_test_vectors(footer, token):
    key = vector_key()
    assert sign_raw(key, PAYLOAD, footer) == token
    assert signing.verify_with(token, key.public_key()) == (PAYLOAD, footer)


@pytest.mark.parametrize(
    ("public", "pid"),
    [
        ("00" * 32, "k4.pid.S_XQmeEwHbbvRmiyfXfHYpLGjXGzjTRSDoT1YtTakWFE"),
        (
            "707172737475767778797a7b7c7d7e7f808182838485868788898a8b8c8d8e8f",
            "k4.pid.9ShR3xc8-qVJ_di0tc9nx0IDIqbatdeM2mqLFBJsKRHs",
        ),
    ],
)
def test_paserk_id_test_vectors(public, pid):
    assert signing.paserk_id(bytes.fromhex(public)) == pid


def test_secret_round_trip():
    key = Ed25519PrivateKey.generate()
    loaded = signing.load_secret(signing.paserk_secret(key))
    assert signing.paserk_public(loaded.public_key()) == signing.paserk_public(key.public_key())
    assert signing.load_public(signing.paserk_public(key.public_key()))


def test_tokens_verify_and_carry_the_key_id_in_the_footer():
    token = signing.sign_token({"kid": signing.current_key().kid, "role": "staff"})
    assert signing.verify_token(token)["role"] == "staff"
    assert json.loads(signing.token_footer(token)) == {"kid": signing.current_key().kid}


def test_tampered_tokens_are_refused():
    token = signing.sign_token({"kid": signing.current_key().kid, "role": "staff"})
    head, body, footer = token.rsplit(".", 2)
    message = signing.b64decode(body)
    forged = message.replace(b"staff", b"owner")
    with pytest.raises(signing.BadToken):
        signing.verify_token(f"{head}.{signing.b64encode(forged)}.{footer}")
    other = Ed25519PrivateKey.generate()
    with pytest.raises(signing.BadToken):
        signing.verify_with(token, other.public_key())


def test_tokens_from_unknown_keys_are_refused():
    stranger = Ed25519PrivateKey.generate()
    pid = signing.paserk_id(stranger.public_key())
    token = sign_raw(stranger, b'{"kid":"%s"}' % pid.encode(), b'{"kid":"%s"}' % pid.encode())
    with pytest.raises(signing.BadToken):
        signing.verify_token(token)


def test_each_key_is_endorsed_by_the_one_before():
    old, new = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    ring_text = f"{signing.paserk_secret(old)}\n{signing.paserk_secret(new)}"
    with override_settings(ACCOUNTS_SIGNING_KEYS=ring_text):
        first, second = signing.key_ring()
        assert signing.current_key() == second
    assert first.endorsed_by is None and second.endorsed_by == first.kid
    old.public_key().verify(second.endorsement, signing.endorsement_message(second.public))


@pytest.mark.parametrize("value", ["", "k4.secret.nope", "k4.public.AAAA", "v4.local.x"])
def test_bad_key_settings_are_refused(value):
    with override_settings(ACCOUNTS_SIGNING_KEYS=value), pytest.raises(ImproperlyConfigured):
        signing.key_ring()


def test_the_same_key_twice_is_refused():
    secret = signing.paserk_secret(Ed25519PrivateKey.generate())
    with (
        override_settings(ACCOUNTS_SIGNING_KEYS=f"{secret} {secret}"),
        pytest.raises(ImproperlyConfigured),
    ):
        signing.key_ring()


@pytest.mark.parametrize("text", ["AA==", "A+/B", "AAA$", "AB"])
def test_strict_base64url(text):
    with pytest.raises(ValueError):
        signing.b64decode(text)
