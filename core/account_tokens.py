"""Orvel account tokens: PASETO v4.public (Ed25519), checked offline.

The accounts server signs a token for each person on each computer
(docs/PHASE8_ACCOUNTS.md). The app checks it with public keys it trusts:

- keys shipped with the app, in `core/account_keys/` (`*.pub`, one line:
  the key as a PASERK `k4.public.…` string);
- keys in the folder named by `SUITE_ACCOUNTS_KEYS` (a self-hosted server);
- newer keys learned from `GET /v1/keys`, each signed by a key already
  trusted (rotation), kept in a file in the data folder. A learned key never
  replaces a shipped one.

A key is named by its PASERK id (`k4.pid.…`), computed from the key itself,
so nothing outside the key can rename it.

Only verification lives here, plus `sign` for the fake server in tests
(core.testing). The wire format is the server's (accounts_server/README.md):
base64url without padding everywhere; the footer is `{"kid": "k4.pid.…"}`;
the claims are `business_id`, `member_id`, `device_id`, `role`, `status`,
`iat`, `sync_by`, `read_only_after` (RFC 3339 times) and `kid`, which must
match the footer.
"""

import base64
import binascii
import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

HEADER = b"v4.public."
ROLES = ("owner", "manager", "staff")
KEY_SIGNING_PREFIX = "orvel key v1\n"
DEVICE_SIGNING_PREFIX = "orvel token v1\n"
PUBLIC_PREFIX = "k4.public."
PID_PREFIX = "k4.pid."


class BadToken(ValueError):
    """Not a token Orvel's keys signed, or not one this app understands."""


def b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def b64d(text: str) -> bytes:
    try:
        text = str(text or "")
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError) as error:
        raise BadToken("Not base64url.") from error


def pae(pieces: list[bytes]) -> bytes:
    """PASETO's pre-authentication encoding."""

    def le64(n: int) -> bytes:
        return (n & 0x7FFFFFFFFFFFFFFF).to_bytes(8, "little")

    return le64(len(pieces)) + b"".join(le64(len(p)) + p for p in pieces)


def _compact(value) -> bytes:
    return json.dumps(value, separators=(",", ":"), sort_keys=True).encode()


def sign(private_key_raw: bytes, claims: dict, kid: str) -> str:
    """A v4.public token (the server's job; used by the fake server in tests)."""
    message, footer = _compact(claims), _compact({"kid": kid})
    signature = Ed25519PrivateKey.from_private_bytes(private_key_raw).sign(
        pae([HEADER, message, footer, b""])
    )
    return HEADER.decode() + b64e(message + signature) + "." + b64e(footer)


def _parts(token: str) -> tuple[bytes, bytes, bytes]:
    if not isinstance(token, str) or not token.startswith(HEADER.decode()):
        raise BadToken("Not a v4.public token.")
    parts = token.split(".")
    if len(parts) != 4:
        raise BadToken("A token needs a footer with its key id.")
    body, footer = b64d(parts[2]), b64d(parts[3])
    if len(body) <= 64:
        raise BadToken("Too short.")
    return body[:-64], body[-64:], footer


def _kid(footer: bytes) -> str:
    try:
        kid = json.loads(footer)["kid"]
    except (ValueError, KeyError, TypeError) as error:
        raise BadToken("No key id.") from error
    if not isinstance(kid, str) or not kid:
        raise BadToken("No key id.")
    return kid


def footer_kid(token: str) -> str:
    return _kid(_parts(token)[2])


def _time(value) -> datetime:
    if not isinstance(value, str):
        raise BadToken("Not a time.")
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as error:
        raise BadToken("Not a time.") from error
    if parsed.tzinfo is None:
        raise BadToken("A time without a timezone.")
    return parsed.astimezone(UTC)


@dataclass(frozen=True)
class Token:
    business_id: str
    member_id: str
    device_id: str
    role: str
    status: str
    issued_at: datetime
    sync_by: datetime
    read_only_after: datetime
    kid: str
    raw: str = field(repr=False)


def verify(token: str, keys: dict[str, bytes]) -> Token:
    """The token's claims, if one of `keys` signed it. Raises BadToken."""
    message, signature, footer = _parts(token)
    kid = _kid(footer)
    key = keys.get(kid)
    if key is None:
        raise BadToken(f"Signed with a key this app doesn't know ({kid}).")
    try:
        Ed25519PublicKey.from_public_bytes(key).verify(
            signature, pae([HEADER, message, footer, b""])
        )
    except (InvalidSignature, ValueError) as error:
        raise BadToken("The signature doesn't match.") from error
    try:
        claims = json.loads(message)
        if not isinstance(claims, dict):
            raise BadToken("No claims.")
        names = ("business_id", "member_id", "device_id", "role")
        texts = {name: claims[name] for name in names}
        if not all(isinstance(v, str) and v for v in texts.values()):
            raise BadToken("Missing claims.")
        if texts["role"] not in ROLES:
            raise BadToken("Unknown role.")
        if claims.get("kid") != kid:
            raise BadToken("The key id in the claims doesn't match the footer.")
        return Token(
            business_id=texts["business_id"],
            member_id=texts["member_id"],
            device_id=texts["device_id"],
            role=texts["role"],
            status=str(claims.get("status") or "active"),
            issued_at=_time(claims["iat"]),
            sync_by=_time(claims["sync_by"]),
            read_only_after=_time(claims["read_only_after"]),
            kid=kid,
            raw=token,
        )
    except (KeyError, ValueError, TypeError) as error:
        if isinstance(error, BadToken):
            raise
        raise BadToken("Claims this app can't read.") from error


# --- trusted keys ----------------------------------------------------------------


def parse_public_key(text: str) -> bytes:
    """The raw key from a PASERK `k4.public.…` string."""
    text = (text or "").strip()
    if not text.startswith(PUBLIC_PREFIX):
        raise BadToken("A public key starts with k4.public.")
    raw = b64d(text[len(PUBLIC_PREFIX) :])
    if len(raw) != 32:
        raise BadToken("Not an Ed25519 public key.")
    return raw


def paserk_public(raw: bytes) -> str:
    return PUBLIC_PREFIX + b64e(raw)


def paserk_id(raw: bytes) -> str:
    """The PASERK `k4.pid` naming a public key."""
    message = (PID_PREFIX + paserk_public(raw)).encode()
    return PID_PREFIX + b64e(hashlib.blake2b(message, digest_size=33).digest())


def bundled_dir() -> Path:
    return Path(__file__).parent / "account_keys"


def load_folder(folder) -> dict[str, bytes]:
    found = {}
    if not folder:
        return found
    folder = Path(folder)
    if not folder.is_dir():
        return found
    for path in sorted(folder.glob("*.pub")):
        try:
            raw = parse_public_key(path.read_text(encoding="utf-8"))
            found[paserk_id(raw)] = raw
        except (OSError, BadToken):
            continue
    return found


def _learned(path) -> dict[str, bytes]:
    if not path:
        return {}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    found = {}
    for text in data.values() if isinstance(data, dict) else ():
        try:
            raw = parse_public_key(text)
            found[paserk_id(raw)] = raw
        except BadToken:
            continue
    return found


def trusted_keys(learned_path=None) -> dict[str, bytes]:
    """{key id: public key}: shipped, then SUITE_ACCOUNTS_KEYS, then learned;
    an earlier source wins a clash."""
    from django.conf import settings

    keys = {}
    for source in (
        _learned(learned_path),
        load_folder(getattr(settings, "SUITE_ACCOUNTS_KEYS", "") or ""),
        load_folder(bundled_dir()),
    ):
        keys.update(source)
    return keys


def key_message(public_key: str) -> bytes:
    """What the previous key signs to endorse `public_key` (a k4.public string)."""
    return (KEY_SIGNING_PREFIX + public_key).encode()


def accept_new_keys(listing, trusted: dict[str, bytes]) -> dict[str, bytes]:
    """New keys from `GET /v1/keys` endorsed by a trusted key (or one
    accepted on the way). Returns only the new ones, by their PASERK id."""
    known, new = dict(trusted), {}
    entries = [e for e in (listing or []) if isinstance(e, dict)]
    progress = True
    while progress:
        progress = False
        for entry in entries:
            text = entry.get("public_key")
            signer = known.get(entry.get("endorsed_by") or "")
            if signer is None or not isinstance(text, str):
                continue
            try:
                raw = parse_public_key(text)
                kid = paserk_id(raw)
                if kid in known or entry.get("kid") not in (None, kid):
                    continue
                Ed25519PublicKey.from_public_bytes(signer).verify(
                    b64d(entry.get("endorsement")), key_message(text)
                )
            except (BadToken, InvalidSignature, ValueError, TypeError):
                continue
            known[kid] = new[kid] = raw
            progress = True
    return new


# --- device keys -------------------------------------------------------------------


def new_device_key() -> tuple[bytes, bytes]:
    """(private, public), raw 32 bytes each."""
    private = Ed25519PrivateKey.generate()
    return private.private_bytes_raw(), private.public_key().public_bytes_raw()


def challenge_message(device_id: str, nonce: str) -> bytes:
    return (DEVICE_SIGNING_PREFIX + device_id + "\n" + nonce).encode()


def sign_challenge(private_raw: bytes, device_id: str, nonce: str) -> str:
    key = Ed25519PrivateKey.from_private_bytes(private_raw)
    return b64e(key.sign(challenge_message(device_id, nonce)))


# --- Owner requests (Phase 8 step 4) -------------------------------------------------------

REQUEST_SIGNING_PREFIX = "orvel request v1\n"


def request_message(device_id: str, nonce: str, method: str, path: str, body: bytes) -> bytes:
    """What an Owner's device signs for a members or devices request: the
    server's `"orvel request v1\\n" + device_id + "\\n" + nonce + "\\n" + METHOD
    + "\\n" + path + "\\n" + sha256_hex(body)`, with the URL's path and the
    exact body bytes sent (empty for GET and DELETE)."""
    digest = hashlib.sha256(body or b"").hexdigest()
    return (
        f"{REQUEST_SIGNING_PREFIX}{device_id}\n{nonce}\n{method.upper()}\n{path}\n{digest}"
    ).encode()


def sign_request(
    private_raw: bytes, device_id: str, nonce: str, method: str, path: str, body: bytes
) -> str:
    key = Ed25519PrivateKey.from_private_bytes(private_raw)
    return b64e(key.sign(request_message(device_id, nonce, method, path, body)))
