"""Owners manage people's Orvel member numbers (Phase 8 step 4,
docs/PHASE8_ACCOUNTS.md).

The accounts server's Owner actions (accounts_server/README.md):
`GET/POST /v1/members`, `PATCH /v1/members/<id>`, `POST /v1/members/<id>/reissue`.
core.accounts calls them first and changes the local user only when the
server agreed; offline, nothing changes.

**Who may act.** Each request is signed by the Owner's device key on this
computer (core.orvel_account; headers `Orvel-Device`, `Orvel-Nonce` from
`GET /v1/challenge`, `Orvel-Signature` over `"orvel request v1\\n" + device_id
+ "\\n" + nonce + "\\n" + METHOD + "\\n" + path + "\\n" + sha256_hex(body)`). Without
an Owner device here, the business number is sent instead
(`Authorization: Business <number>`).

**The business number** is kept on Owners' computers, in the data folder's
`orvel-account/business-number.json`, one copy per Owner, each encrypted with
AES-GCM under a key derived (Argon2id, its own salt) from that Owner's Orvel
password, as core.team_admin keeps the admin login. It is opened when they
sign in and held in memory alongside their device key, never written
anywhere in the clear.

**Labels** ("Priya Shah (priya)") let the Owner pages on the website (step 5)
show who a number belongs to, without the server reading it:

    key   = HKDF-SHA256(ikm = the business number, 20 characters, upper case,
                        no dashes, as ASCII; salt = none (32 zero bytes);
                        info = "orvel label v1"; length = 32 bytes)
    nonce = 12 random bytes
    label = base64url-without-padding(nonce || AES-256-GCM(key, nonce,
                                      UTF-8 text, no associated data))

(the AES-GCM output is the ciphertext followed by its 16-byte tag). An app
that doesn't hold the business number sends no label.
"""

import json
import logging
import secrets
import threading
from dataclasses import dataclass
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from core import account_tokens, orvel_account, team_login
from core.orvel_account import AccountError, Offline
from core.roles import Role

log = logging.getLogger(__name__)

LABEL_INFO = b"orvel label v1"
LABEL_MAX_CHARACTERS = 200  # the server takes up to 1024 bytes
FILE_NAME = "business-number.json"
ROLE_NAMES = {Role.OWNER: "owner", Role.MANAGER: "manager", Role.STAFF: "staff"}
ROLES = {name: role for role, name in ROLE_NAMES.items()}

NEEDS_OWNER = (
    "Orvel can't tell from this computer that you're the business's Owner. Sign out and in "
    "again, or keep the business number on this computer (Users → Business number)."
)
LAST_OWNER = (
    "Orvel's account server says this is the business's only active Owner. "
    "Make someone else an Owner first."
)


class LastOwner(AccountError):
    pass


def is_on() -> bool:
    """People here have member numbers: accounts are on and the business is linked."""
    return orvel_account.is_linked()


def display(number: str) -> str:
    """`MABC-DEFG-…` in groups of four, for reading out and printing."""
    return "-".join(number[i : i + 4] for i in range(0, len(number), 4))


# --- labels ------------------------------------------------------------------------------


def label_key(business_number: str) -> bytes:
    number = orvel_account.normalize_number(business_number, prefix="B")
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=LABEL_INFO).derive(
        number.encode("ascii")
    )


def encrypt_label(business_number: str, text: str) -> str:
    nonce = secrets.token_bytes(12)
    sealed = AESGCM(label_key(business_number)).encrypt(nonce, text.encode("utf-8"), None)
    return account_tokens.b64e(nonce + sealed)


def decrypt_label(business_number: str, label: str) -> str:
    """The text of a label (ValueError if this business number didn't make it)."""
    raw = account_tokens.b64d(label)
    try:
        return AESGCM(label_key(business_number)).decrypt(raw[:12], raw[12:], None).decode("utf-8")
    except (InvalidTag, ValueError) as error:
        raise ValueError("Not a label of this business.") from error


def label_text(user) -> str:
    name = user.get_full_name().strip()
    text = f"{name} ({user.get_username()})" if name else user.get_username()
    return text[:LABEL_MAX_CHARACTERS]


def _label(owner, user) -> str | None:
    number = held_number(owner.pk) if owner is not None else None
    return encrypt_label(number, label_text(user)) if number else None


# --- the business number, kept under Owners' passwords -----------------------------------


def _path() -> Path:
    return orvel_account.folder() / FILE_NAME


def _name(user) -> str:
    return user.get_username().strip().lower()


def _context(username: str) -> str:
    return f"orvel-business-number:{username}"


def _wraps() -> list[dict]:
    try:
        found = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [w for w in found if isinstance(w, dict)] if isinstance(found, list) else []


def _save(wraps: list[dict]) -> None:
    if wraps:
        orvel_account._write(_path(), wraps)  # 0600, written whole
    else:
        _path().unlink(missing_ok=True)


def _derive(password: str, entry: dict) -> bytes:
    return team_login.derive_bytes(
        password,
        entry["salt"],
        time_cost=entry["time_cost"],
        memory_cost=entry["memory_cost"],
        parallelism=entry["parallelism"],
    )


def has_kept_number(user) -> bool:
    return any(w.get("username") == _name(user) for w in _wraps())


def keep_number(user, number: str, password: str) -> None:
    """Keep the business number on this computer, locked under `user`'s password."""
    from core import user_keys

    number = orvel_account.normalize_number(number, prefix="B")
    entry = {"username": _name(user), "salt": team_login.new_salt(), **team_login.kdf_params()}
    entry["data"] = user_keys.encrypt(
        _derive(password, entry), number.encode("ascii"), _context(entry["username"])
    )
    _save([*(w for w in _wraps() if w.get("username") != entry["username"]), entry])
    _hold(user.pk, number)


def _open(user, password: str) -> str | None:
    from core import user_keys

    entry = next((w for w in _wraps() if w.get("username") == _name(user)), None)
    if entry is None:
        return None
    try:
        plain = user_keys.decrypt(_derive(password, entry), entry["data"], _context(_name(user)))
    except (user_keys.CantOpen, KeyError, TypeError, ValueError):
        return None
    return plain.decode("ascii")


_numbers: dict[str, str] = {}
_numbers_lock = threading.Lock()


def _hold(user_id, number: str) -> None:
    with _numbers_lock:
        _numbers[str(user_id)] = number


def held_number(user_id) -> str | None:
    """The business number, while this Owner is signed in here (it lives as
    long as their device key is held: core.orvel_account)."""
    with _numbers_lock:
        number = _numbers.get(str(user_id))
    if number and orvel_account._held_key(user_id) is None:
        drop(user_id)
        return None
    return number


def drop(user_id) -> None:
    with _numbers_lock:
        _numbers.pop(str(user_id), None)


def forget(user) -> None:
    """No more business number for `user` on this computer (not an Owner any
    more, switched off, or a password that can't open it)."""
    drop(user.pk)
    _save([w for w in _wraps() if w.get("username") != _name(user)])


def signed_in(user, password: str) -> None:
    number = _open(user, password)
    if number:
        _hold(user.pk, number)


def password_changed(user, password: str) -> None:
    """Locked again under the new password while it's held; otherwise the old
    copy can't be opened any more, so it goes."""
    if not has_kept_number(user):
        return
    number = held_number(user.pk)
    if number:
        keep_number(user, number, password)
    else:
        forget(user)


def check_number(number: str) -> str:
    """Ask the server whether this is the business number of this business.
    Returns it normalised; AccountError (or Offline) if not."""
    number = orvel_account.normalize_number(number, prefix="B")
    code, answer = orvel_account._call(
        "GET", "/v1/members", headers={"Authorization": f"Business {number}"}
    )
    if code in (401, 403):
        raise AccountError("Orvel doesn't know that business number. Check it and try again.")
    if code != 200:
        _refuse(code, answer)
    if answer.get("business_id") != orvel_account.business_id():
        raise AccountError("That business number belongs to another business.")
    return number


# --- signed requests ---------------------------------------------------------------------


@dataclass
class _Authority:
    device_id: str = ""
    private: bytes | None = None
    business_number: str = ""


def _authorities(owner) -> list[_Authority]:
    """How `owner` can prove to the server that they're an Owner, best first."""
    found = []
    if owner is not None:
        state = orvel_account.device_state(owner.pk)
        private = orvel_account._held_key(owner.pk)
        token = orvel_account._token_of(state) if state.get("device_id") else None
        if (
            private is not None
            and token is not None
            and token.role == "owner"
            and token.device_id == state["device_id"]
            and token.business_id == orvel_account.business_id()
        ):
            found.append(_Authority(device_id=token.device_id, private=private))
        number = held_number(owner.pk)
        if number:
            found.append(_Authority(business_number=number))
    if not found:
        raise AccountError(NEEDS_OWNER)
    return found


def _headers(authority: _Authority, method: str, path: str, body: dict | None) -> dict:
    if authority.business_number:
        return {"Authorization": f"Business {authority.business_number}"}
    code, answer = orvel_account._call("GET", "/v1/challenge")
    nonce = answer.get("nonce", "")
    if code != 200 or not nonce:
        raise Offline("Orvel's account server isn't answering right now. Try again later.")
    signature = account_tokens.sign_request(
        authority.private,
        authority.device_id,
        nonce,
        method,
        orvel_account.request_path(path),
        orvel_account.encode_body(body),
    )
    return {
        "Orvel-Device": authority.device_id,
        "Orvel-Nonce": nonce,
        "Orvel-Signature": signature,
    }


def _owner_call(owner, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    """An Owner action, signed by the Owner's device (or with the business
    number when the device isn't accepted or there is none)."""
    code, answer = 0, {}
    for authority in _authorities(owner):
        code, answer = orvel_account._call(
            method, path, body, headers=_headers(authority, method, path, body)
        )
        if code not in (401, 403):
            break
    return code, answer


def _refuse(code: int, answer: dict):
    error = answer.get("error") if isinstance(answer, dict) else None
    if code == 409 and error == "last_owner":
        raise LastOwner(LAST_OWNER)
    if code == 429:
        raise AccountError("Orvel is busy. Wait a minute and try again.")
    if code in (401, 403):
        raise AccountError(
            "Orvel didn't accept this as coming from the business's Owner. Check your account "
            "(the banner's Check now), or keep the business number on this computer."
        )
    if code == 404:
        raise AccountError("Orvel doesn't know this person's member number. Give them a new one.")
    raise AccountError("Orvel couldn't do that just now. Try again later.")


def _member_number(answer: dict) -> str:
    try:
        return orvel_account.normalize_number(answer.get("member_number", ""))
    except AccountError as error:
        raise AccountError("Orvel's answer couldn't be read. Try again later.") from error


# --- the Owner actions ------------------------------------------------------------------


def add_member(owner, role: Role, user=None) -> tuple[str, str]:
    """A new member number for someone with `role` (labelled with `user`'s
    name when the business number is held). Returns (member id, number)."""
    body = {"role": ROLE_NAMES[role]}
    label = _label(owner, user) if user is not None else None
    if label:
        body["label"] = label
    code, answer = _owner_call(owner, "POST", "/v1/members", body)
    if code != 201:
        _refuse(code, answer)
    member_id = answer.get("member_id")
    if not isinstance(member_id, str) or not member_id:
        raise AccountError("Orvel's answer couldn't be read. Try again later.")
    return member_id, _member_number(answer)


def reissue(owner, member_id: str) -> str:
    """A new number for this member: the old one and their devices stop
    working. Returns the new number."""
    code, answer = _owner_call(owner, "POST", f"/v1/members/{member_id}/reissue")
    if code != 200:
        _refuse(code, answer)
    return _member_number(answer)


def change(owner, member_id: str, *, role: Role | None = None, revoke=False, user=None) -> dict:
    """Change a member's role and/or switch their number off; the label
    follows `user`'s name when the business number is held."""
    body = {}
    if role is not None:
        body["role"] = ROLE_NAMES[role]
    if revoke:
        body["status"] = "revoked"
    label = _label(owner, user) if user is not None else None
    if label:
        body["label"] = label
    if not body:
        return {}
    code, answer = _owner_call(owner, "PATCH", f"/v1/members/{member_id}", body)
    if code != 200:
        _refuse(code, answer)
    return answer


def members(owner) -> list[dict]:
    """The business's members as the server has them."""
    code, answer = _owner_call(owner, "GET", "/v1/members")
    if code != 200:
        _refuse(code, answer)
    if answer.get("business_id") != orvel_account.business_id():
        raise AccountError("Orvel's answer was for another business.")
    found = answer.get("members")
    return [m for m in found if isinstance(m, dict)] if isinstance(found, list) else []
