"""The website password for Orvel's Owner pages, set from the app (Phase 8 step 5b,
docs/PHASE8_ACCOUNTS.md).

The Owner pages at the accounts server are opened with the business ID (10 digits) and a
website password. The website itself sets it with the business number; an Owner who keeps
the business number on this computer (core.orvel_members) can set it here instead. The
scheme is the browser's (accounts_server/accounts/static/accounts/owner.js):

    bits     = PBKDF2-HMAC-SHA256(password, NFC, as UTF-8;
                                  salt = "orvel website v1\\n" + the 10-digit business ID;
                                  600 000 rounds; 64 bytes)
    wrap key = bits[0:32]   (never leaves this computer)
    proof    = bits[32:64]  (what the server checks; it keeps only a hash of it)
    wrapped  = base64url(12-byte nonce || AES-256-GCM(wrap key, the label key,
                         associated data "orvel label key v1"))

and the business name goes as a label (core.orvel_members.encrypt_label). The password
and the name never reach the server in the clear.
"""

import hashlib
import secrets
import unicodedata

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from core import account_tokens, orvel_members
from core.orvel_account import AccountError

SALT = "orvel website v1\n"
ROUNDS = 600_000
WRAP_CONTEXT = b"orvel label key v1"
MIN_LENGTH = 10
NAME_MAX_CHARACTERS = 120

NEEDS_NUMBER = (
    "Keep the business number on this computer first: the website password is locked to it "
    "so the Owner pages can show names."
)


def derive(password: str, public_id: str) -> tuple[bytes, bytes]:
    """(wrap key, proof) for a password and business ID."""
    bits = hashlib.pbkdf2_hmac(
        "sha256",
        unicodedata.normalize("NFC", password).encode("utf-8"),
        (SALT + public_id).encode("ascii"),
        ROUNDS,
        64,
    )
    return bits[:32], bits[32:]


def wrap(wrap_key: bytes, label_key: bytes) -> str:
    nonce = secrets.token_bytes(12)
    return account_tokens.b64e(nonce + AESGCM(wrap_key).encrypt(nonce, label_key, WRAP_CONTEXT))


def display_id(public_id: str) -> str:
    return f"{public_id[:5]}-{public_id[5:]}" if len(public_id) == 10 else public_id


def _public_id(owner) -> str:
    code, answer = orvel_members._owner_call(owner, "GET", "/v1/members")
    public_id = answer.get("public_id") if code == 200 and isinstance(answer, dict) else None
    if code != 200:
        orvel_members._refuse(code, answer)
    if not (isinstance(public_id, str) and len(public_id) == 10 and public_id.isdigit()):
        raise AccountError("Orvel's account server needs updating before this works.")
    return public_id


def set_password(owner, password: str, name: str) -> str:
    """Set the Owner pages' password (and the business name shown there) for `owner`'s
    business. Returns the business ID, as shown, to sign in with."""
    number = orvel_members.held_number(owner.pk)
    if not number:
        raise AccountError(NEEDS_NUMBER)
    if len(password) < MIN_LENGTH:
        raise AccountError(f"Use at least {MIN_LENGTH} characters.")
    public_id = _public_id(owner)
    wrap_key, proof = derive(password, public_id)
    body = {
        "proof": account_tokens.b64e(proof),
        "wrapped_key": wrap(wrap_key, orvel_members.label_key(number)),
    }
    name = name.strip()[:NAME_MAX_CHARACTERS]
    body["label"] = orvel_members.encrypt_label(number, name) if name else None
    code, answer = orvel_members._owner_call(owner, "PUT", "/v1/business/website", body)
    if code in (404, 405):
        raise AccountError("Orvel's account server needs updating before this works.")
    if code != 200:
        orvel_members._refuse(code, answer)
    return display_id(answer.get("public_id") or public_id)
