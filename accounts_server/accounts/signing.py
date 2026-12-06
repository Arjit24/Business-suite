"""Signing keys and PASETO v4.public tokens (Ed25519).

Keys are written as PASERK strings (``k4.secret.…``, ``k4.public.…``) and named by their
PASERK id (``k4.pid.…``), so any PASETO library can read them. The server's keys come from
``ACCOUNTS_SIGNING_KEYS``, oldest first; the newest signs tokens. Each key after the first is
endorsed by the one before it, so an app that trusts an old key can check a new one
(``GET /v1/keys``).

The few lines of PASETO here follow the v4.public specification exactly (pre-authentication
encoding, header, footer); ``tests/test_signing.py`` checks them against the published test
vectors.
"""

import base64
import hashlib
import json
from dataclasses import dataclass
from functools import lru_cache

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

HEADER = b"v4.public."
SECRET_PREFIX = "k4.secret."  # noqa: S105 - a format prefix, not a secret
PUBLIC_PREFIX = "k4.public."
PID_PREFIX = "k4.pid."
ENDORSEMENT_CONTEXT = "orvel key v1\n"


class BadToken(ValueError):
    """A token that is malformed, signed by an unknown key, or not signed correctly."""


def b64encode(data: bytes) -> str:
    """base64url without padding (PASETO's and this API's encoding)."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64decode(text: str) -> bytes:
    """Strict base64url without padding; ``ValueError`` on anything else."""
    if not isinstance(text, str) or "=" in text:
        raise ValueError("Not base64url without padding.")
    try:
        raw = text.encode("ascii")
        data = base64.urlsafe_b64decode(raw + b"=" * (-len(raw) % 4))
    except (UnicodeEncodeError, ValueError) as error:
        raise ValueError("Not base64url without padding.") from error
    if b64encode(data) != text:  # refuse non-canonical encodings
        raise ValueError("Not base64url without padding.")
    return data


def pae(*pieces: bytes) -> bytes:
    """PASETO pre-authentication encoding."""

    def le64(n: int) -> bytes:
        return (n & 0x7FFF_FFFF_FFFF_FFFF).to_bytes(8, "little")

    return le64(len(pieces)) + b"".join(le64(len(p)) + p for p in pieces)


def public_bytes(public_key: Ed25519PublicKey) -> bytes:
    return public_key.public_bytes(Encoding.Raw, PublicFormat.Raw)


def paserk_public(public_key: Ed25519PublicKey | bytes) -> str:
    raw = public_key if isinstance(public_key, bytes) else public_bytes(public_key)
    if len(raw) != 32:
        raise ValueError("An Ed25519 public key is 32 bytes.")
    return PUBLIC_PREFIX + b64encode(raw)


def paserk_secret(private_key: Ed25519PrivateKey) -> str:
    seed = private_key.private_bytes_raw()
    return SECRET_PREFIX + b64encode(seed + public_bytes(private_key.public_key()))


def paserk_id(public_key: Ed25519PublicKey | bytes) -> str:
    """The PASERK ``k4.pid`` of a public key."""
    message = (PID_PREFIX + paserk_public(public_key)).encode()
    return PID_PREFIX + b64encode(hashlib.blake2b(message, digest_size=33).digest())


def load_secret(text: str) -> Ed25519PrivateKey:
    if not text.startswith(SECRET_PREFIX):
        raise ValueError("A signing key must start with k4.secret.")
    data = b64decode(text[len(SECRET_PREFIX) :])
    if len(data) != 64:
        raise ValueError("A k4.secret key is 64 bytes.")
    key = Ed25519PrivateKey.from_private_bytes(data[:32])
    if public_bytes(key.public_key()) != data[32:]:
        raise ValueError("The public half of this k4.secret key doesn't match.")
    return key


def load_public(text: str) -> Ed25519PublicKey:
    if not text.startswith(PUBLIC_PREFIX):
        raise ValueError("A public key must start with k4.public.")
    data = b64decode(text[len(PUBLIC_PREFIX) :])
    if len(data) != 32:
        raise ValueError("A k4.public key is 32 bytes.")
    return Ed25519PublicKey.from_public_bytes(data)


def endorsement_message(new_public: str) -> bytes:
    return (ENDORSEMENT_CONTEXT + new_public).encode()


@dataclass(frozen=True)
class SigningKey:
    private: Ed25519PrivateKey
    kid: str
    public: str  # PASERK k4.public
    endorsed_by: str | None
    endorsement: bytes | None


@lru_cache(maxsize=4)
def _parse_ring(text: str) -> tuple[SigningKey, ...]:
    entries = text.split()
    if not entries:
        raise ImproperlyConfigured(
            "Set ACCOUNTS_SIGNING_KEYS (make one with `manage.py make_signing_key`)."
        )
    ring: list[SigningKey] = []
    for entry in entries:
        try:
            private = load_secret(entry)
        except ValueError as error:
            raise ImproperlyConfigured(f"ACCOUNTS_SIGNING_KEYS: {error}") from None
        public = paserk_public(private.public_key())
        previous = ring[-1] if ring else None
        ring.append(
            SigningKey(
                private=private,
                kid=paserk_id(private.public_key()),
                public=public,
                endorsed_by=previous.kid if previous else None,
                endorsement=previous.private.sign(endorsement_message(public))
                if previous
                else None,
            )
        )
    if len({k.kid for k in ring}) != len(ring):
        raise ImproperlyConfigured("ACCOUNTS_SIGNING_KEYS lists the same key twice.")
    return tuple(ring)


def key_ring() -> tuple[SigningKey, ...]:
    """All signing keys, oldest first."""
    return _parse_ring(settings.ACCOUNTS_SIGNING_KEYS)


def current_key() -> SigningKey:
    return key_ring()[-1]


def sign_token(claims: dict, key: SigningKey | None = None) -> str:
    """A PASETO v4.public token for ``claims``, with the key id in the footer."""
    key = key or current_key()
    message = json.dumps(claims, separators=(",", ":"), sort_keys=True).encode()
    footer = json.dumps({"kid": key.kid}, separators=(",", ":")).encode()
    signature = key.private.sign(pae(HEADER, message, footer, b""))
    return (HEADER + b64encode(message + signature).encode()).decode() + "." + b64encode(footer)


def token_footer(token: str) -> bytes:
    parts = token.split(".")
    if len(parts) != 4 or parts[0] != "v4" or parts[1] != "public":
        raise BadToken("Not a v4.public token with a footer.")
    try:
        return b64decode(parts[3])
    except ValueError:
        raise BadToken("Bad footer.") from None


def verify_with(token: str, public_key: Ed25519PublicKey) -> tuple[bytes, bytes]:
    """(message, footer) of a v4.public token signed by ``public_key``, or ``BadToken``."""
    parts = token.split(".")
    if len(parts) not in (3, 4) or parts[0] != "v4" or parts[1] != "public":
        raise BadToken("Not a v4.public token.")
    try:
        body = b64decode(parts[2])
        footer = b64decode(parts[3]) if len(parts) == 4 else b""
    except ValueError:
        raise BadToken("Bad encoding.") from None
    if len(body) < 64:
        raise BadToken("Too short.")
    message, signature = body[:-64], body[-64:]
    try:
        public_key.verify(signature, pae(HEADER, message, footer, b""))
    except InvalidSignature:
        raise BadToken("Bad signature.") from None
    return message, footer


def verify_token(token: str) -> dict:
    """The claims of a token signed by any key in the ring, or ``BadToken``."""
    try:
        kid = json.loads(token_footer(token))["kid"]
    except (ValueError, KeyError, TypeError):
        raise BadToken("No key id in the footer.") from None
    key = next((k for k in key_ring() if k.kid == kid), None)
    if key is None:
        raise BadToken("Unknown key.")
    message, _ = verify_with(token, key.private.public_key())
    claims = json.loads(message)
    if claims.get("kid") != kid:
        raise BadToken("Key id mismatch.")
    return claims
