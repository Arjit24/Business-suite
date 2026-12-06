"""Orvel accounts on this computer (Phase 8 step 3, docs/PHASE8_ACCOUNTS.md).

A business is linked to an Orvel account by its business id
(`BusinessProfile.orvel_business_id`, so it is shared in team mode and kept
in backups). Each person who signs in on this computer enrols it once with
their member number: the app makes an Ed25519 device key, locks it under the
person's Orvel password (Argon2id + AES-GCM, as core.user_keys), and sends
the public half to the accounts server, which answers with a signed token
(core.account_tokens). The member number is not kept.

Per computer, in `SUITE_ACCOUNTS_DIR` (the data folder's `orvel-account/`),
never in the shared team database:

- `people/<user id>.json`: device id, member id, the locked device key, the
  latest token and when it was last synced (or `revoked`);
- `clock.json`: the latest time this computer has seen;
- `keys.json`: newer server keys learned through rotation.

The device key is opened at sign-in and held in this process's memory (never
on disk); the desktop loop (`refresh_due`) refreshes each signed-in person's
token every 4 hours. Requests never wait for the server, except the "Check
now" button and enrolment, which the person asks for.

How old the token is decides what the person sees (`status`): nothing under 2
days, a banner up to 14 days, then read-only (`AccountMiddleware`). If the
computer's clock is behind the latest time seen, the token counts as expired
until the next sync. A "revoked" answer signs the person out on this
computer, forgets the device key and (outside team mode) switches the local
account off.

Off (local-only) when `SUITE_ACCOUNTS_URL` is empty, when no server key is
trusted, or when the business isn't linked yet: then nothing here applies.
"""

import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from core import account_tokens, team_login
from core.account_tokens import BadToken, Token

log = logging.getLogger(__name__)

SYNC_EVERY = timedelta(hours=4)
CLOCK_SLACK = timedelta(minutes=5)  # clocks drift; only a real jump back counts
TIMEOUT = 15  # seconds per call to the server
NEW_ACCOUNT_PATH = "/new"  # the server's page that creates a business (Turnstile)

OK, WARN, READ_ONLY, NEEDS_MEMBER, REVOKED, OFF = (
    "ok",
    "warn",
    "read_only",
    "needs_member",
    "revoked",
    "off",
)


class AccountError(Exception):
    """Something the person should read: the server refused, or can't be reached."""


class Offline(AccountError):
    pass


class Revoked(AccountError):
    pass


# --- settings and paths --------------------------------------------------------------


def server_url() -> str:
    return (getattr(settings, "SUITE_ACCOUNTS_URL", "") or "").rstrip("/")


def new_account_url() -> str:
    return server_url() + NEW_ACCOUNT_PATH if server_url() else ""


def folder() -> Path:
    found = getattr(settings, "SUITE_ACCOUNTS_DIR", None)
    if found:
        return Path(found)
    return Path(getattr(settings, "DATA_DIR", settings.BASE_DIR)) / "orvel-account"


def _keys_file() -> Path:
    return folder() / "keys.json"


def trusted_keys() -> dict[str, bytes]:
    return account_tokens.trusted_keys(_keys_file())


def is_on() -> bool:
    """Accounts are checked on this install (a server and a key to trust)."""
    return bool(server_url()) and bool(trusted_keys())


def business_id() -> str:
    from core.models import BusinessProfile

    profile = BusinessProfile.current()
    return (profile.orvel_business_id if profile else "") or ""


def is_linked() -> bool:
    return is_on() and bool(business_id())


def link_business(bid: str) -> None:
    from core.models import BusinessProfile

    profile = BusinessProfile.get()
    if profile.orvel_business_id != bid:
        profile.orvel_business_id = bid
        profile.save()


# --- numbers ------------------------------------------------------------------------

NUMBER_LENGTH = 20  # the B or M and 19 random characters
_LOOKALIKES = str.maketrans({"I": "1", "L": "1", "O": "0"})
_CROCKFORD = re.compile(r"^[0-9A-HJKMNP-TV-Z]+$")


def normalize_number(text: str, prefix: str = "M") -> str:
    """A number as typed (any case, dashes, spaces, look-alike letters) in
    the server's form. Raises AccountError if it can't be one."""
    cleaned = re.sub(r"[\s\-]", "", (text or "").upper())
    if cleaned[:1] == prefix:
        cleaned = prefix + cleaned[1:].translate(_LOOKALIKES)
    else:
        cleaned = cleaned.translate(_LOOKALIKES)
    if len(cleaned) != NUMBER_LENGTH or not _CROCKFORD.match(cleaned):
        raise AccountError("That doesn't look like an Orvel number. Check it and try again.")
    if not cleaned.startswith(prefix):
        kind = "member" if prefix == "M" else "business"
        raise AccountError(f"A {kind} number starts with {prefix}.")
    return cleaned


# --- the server ---------------------------------------------------------------------


def _ssl_context():
    import ssl

    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:  # pragma: no cover
        return ssl.create_default_context()


def encode_body(body: dict | None) -> bytes:
    """The exact bytes sent for `body` (Owner requests sign their hash)."""
    if body is None:
        return b""
    return json.dumps(body, separators=(",", ":"), sort_keys=True).encode()


def _http(
    method: str, url: str, body: dict | None, headers: dict | None = None
) -> tuple[int, dict]:
    data = encode_body(body) if body is not None else None
    request = urllib.request.Request(  # noqa: S310 (the accounts server's https URL)
        url,
        data=data,
        method=method,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            **(headers or {}),
        },
    )
    try:
        with urllib.request.urlopen(  # noqa: S310
            request, timeout=TIMEOUT, context=_ssl_context()
        ) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        try:
            return error.code, json.loads(error.read() or b"{}")
        except ValueError:
            return error.code, {}


# Tests swap this for core.testing.FakeAccountsServer.
_transport = _http


def request_path(path: str) -> str:
    """The URL path the server sees for `path` (with any prefix of SUITE_ACCOUNTS_URL)."""
    from urllib.parse import urlsplit

    return urlsplit(server_url() + path).path


def _call(
    method: str, path: str, body: dict | None = None, headers: dict | None = None
) -> tuple[int, dict]:
    if not server_url():
        raise Offline("This install isn't connected to Orvel accounts.")
    try:
        status, answer = _transport(method, server_url() + path, body, headers or {})
    except (OSError, ValueError) as error:
        raise Offline("Can't reach Orvel right now. Check the internet connection.") from error
    if not isinstance(answer, dict):
        answer = {}
    if status >= 500:
        raise Offline("Orvel's account server isn't answering right now. Try again later.")
    return status, answer


def update_keys() -> int:
    """Learn newer server keys (each signed by one already trusted)."""
    status, answer = _call("GET", "/v1/keys")
    if status != 200:
        return 0
    new = account_tokens.accept_new_keys(answer.get("keys"), trusted_keys())
    if new:
        learned = _read(_keys_file())
        learned.update({kid: account_tokens.paserk_public(raw) for kid, raw in new.items()})
        _write(_keys_file(), learned)
    return len(new)


def _verified(raw: str) -> Token:
    try:
        return account_tokens.verify(raw, trusted_keys())
    except BadToken:
        if update_keys():  # signed with a newer key: learn it
            return account_tokens.verify(raw, trusted_keys())
        raise


# --- files ---------------------------------------------------------------------------


def _read(path: Path) -> dict:
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    partial = path.with_suffix(".part")
    fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
    os.replace(partial, path)


def _person_file(user_id) -> Path:
    return folder() / "people" / f"{user_id}.json"


def device_state(user_id) -> dict:
    return _read(_person_file(user_id))


def _save_state(user_id, state: dict) -> None:
    _write(_person_file(user_id), state)


def forget_device(user_id) -> None:
    _person_file(user_id).unlink(missing_ok=True)
    _drop(user_id)


# --- the clock -----------------------------------------------------------------------


def _now() -> datetime:
    return timezone.now().astimezone(UTC)


def latest_seen() -> datetime | None:
    text = _read(folder() / "clock.json").get("latest")
    try:
        return datetime.fromisoformat(text).astimezone(UTC) if text else None
    except ValueError:
        return None


def note_time(now: datetime | None = None, *, reset: bool = False) -> None:
    """Remember the latest time seen (`reset`: trust this one, after a sync)."""
    now = now or _now()
    seen = latest_seen()
    if reset or seen is None or now > seen + timedelta(minutes=1):
        _write(folder() / "clock.json", {"latest": now.isoformat()})


def clock_behind(now: datetime | None = None) -> bool:
    seen = latest_seen()
    return seen is not None and (now or _now()) < seen - CLOCK_SLACK


# --- device keys, locked and held ------------------------------------------------------


def _lock(user_id, password: str, private: bytes) -> dict:
    kdf = {"salt": team_login.new_salt(), **team_login.kdf_params()}
    key = team_login.derive_bytes(
        password,
        kdf["salt"],
        time_cost=kdf["time_cost"],
        memory_cost=kdf["memory_cost"],
        parallelism=kdf["parallelism"],
    )
    from core import user_keys

    return {"kdf": kdf, "data": user_keys.encrypt(key, private, f"orvel-device-key:{user_id}")}


def _unlock(user_id, password: str, lock: dict) -> bytes | None:
    from core import user_keys

    try:
        kdf = lock["kdf"]
        key = team_login.derive_bytes(
            password,
            kdf["salt"],
            time_cost=kdf["time_cost"],
            memory_cost=kdf["memory_cost"],
            parallelism=kdf["parallelism"],
        )
        return user_keys.decrypt(key, lock["data"], f"orvel-device-key:{user_id}")
    except (user_keys.CantOpen, KeyError, TypeError, ValueError):
        return None


@dataclass
class _Open:
    private: bytes
    used: float
    business_id: str
    wake: bool = False  # refresh at the next loop, whatever the time


_held: dict[str, _Open] = {}
_held_lock = threading.Lock()
_wake = threading.Event()


def _hold(user_id, private: bytes, bid: str, *, wake=True) -> None:
    with _held_lock:
        _held[str(user_id)] = _Open(private, time.monotonic(), bid, wake)
    if wake:
        _wake.set()


def _held_key(user_id) -> bytes | None:
    with _held_lock:
        found = _held.get(str(user_id))
        return found.private if found else None


def touch(user_id) -> None:
    with _held_lock:
        found = _held.get(str(user_id))
        if found:
            found.used = time.monotonic()


def _drop(user_id) -> None:
    with _held_lock:
        _held.pop(str(user_id), None)


def forget_all() -> None:
    with _held_lock:
        _held.clear()


def wait_for_work(seconds: float) -> None:
    """The desktop loop sleeps here; a sign-in or "Check now" wakes it."""
    _wake.wait(seconds)
    _wake.clear()


# --- what the person sees ------------------------------------------------------------


@dataclass(frozen=True)
class Status:
    kind: str
    days: int = 0  # since the last sync
    read_only_from: datetime | None = None
    reason: str = ""  # "clock", "old", "bad_token"

    @property
    def read_only(self) -> bool:
        return self.kind == READ_ONLY

    @property
    def banner(self) -> bool:
        return self.kind in (WARN, READ_ONLY)


def _token_of(state: dict) -> Token | None:
    raw = state.get("token")
    if not raw:
        return None
    try:
        return account_tokens.verify(raw, trusted_keys())
    except BadToken:
        return None


def status(user, now: datetime | None = None, *, bid: str | None = None) -> Status:
    if not is_on():
        return Status(OFF)
    bid = business_id() if bid is None else bid
    if not bid:
        return Status(OFF)
    state = device_state(user.pk)
    if state.get("revoked"):
        return Status(REVOKED)
    if not state.get("device_id"):
        return Status(NEEDS_MEMBER)
    token = _token_of(state)
    if token is None or token.business_id != bid or token.device_id != state["device_id"]:
        return Status(READ_ONLY, reason="bad_token")
    now = now or _now()
    days = max(0, (now - token.issued_at).days)
    if clock_behind(now):
        return Status(READ_ONLY, days, token.read_only_after, reason="clock")
    if now >= token.read_only_after:
        return Status(READ_ONLY, days, token.read_only_after, reason="old")
    if now >= token.sync_by:
        return Status(WARN, days, token.read_only_after)
    return Status(OK, days, token.read_only_after)


# --- sign-in and enrolment -------------------------------------------------------------


def signed_in(user, password: str) -> None:
    """At sign-in (password already checked): open this person's device key
    and hold it, or make one (locked under the password) for enrolment."""
    if not is_linked():
        return
    bid = business_id()
    state = device_state(user.pk)
    if state.get("revoked"):
        # Signed in again (so the account is on here): start over with a new
        # key; only a new member number (reissued by an Owner) enrols it.
        state = {}
    private = _unlock(user.pk, password, state["lock"]) if state.get("lock") else None
    if private is None:
        # New here, or the password was changed elsewhere: a new key, to be
        # enrolled with the member number.
        private, public = account_tokens.new_device_key()
        state = {
            "public_key": account_tokens.b64e(public),
            "lock": _lock(user.pk, password, private),
        }
        _save_state(user.pk, state)
    _hold(user.pk, private, bid, wake=bool(state.get("device_id")))
    from core import orvel_members

    orvel_members.signed_in(user, password)  # an Owner's business number, if kept here


def key_is_open(user) -> bool:
    return _held_key(user.pk) is not None


def can_enrol_without_password(user) -> bool:
    return _held_key(user.pk) is not None and bool(device_state(user.pk).get("lock"))


@dataclass
class Enrolment:
    token: Token
    private: bytes
    public_key: str


def register(member_number: str, private: bytes | None = None) -> Enrolment:
    """Send a member number and a device key to the server."""
    number = normalize_number(member_number)
    if private is None:
        private, public = account_tokens.new_device_key()
    else:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        public = Ed25519PrivateKey.from_private_bytes(private).public_key().public_bytes_raw()
    public_key = account_tokens.b64e(public)
    code, answer = _call("POST", "/v1/devices", {"member_number": number, "public_key": public_key})
    if code == 429:
        raise AccountError("Too many tries. Wait a few minutes and try again.")
    if code == 403:
        raise Revoked("That member number has been switched off. Ask your Owner for a new one.")
    if code != 201:  # 401 unknown_number, 400 bad_request
        raise AccountError("Orvel doesn't know that member number. Check it and try again.")
    try:
        token = _verified(answer.get("token", ""))
    except BadToken as error:
        raise AccountError("Orvel's answer couldn't be checked. Try again later.") from error
    said = (answer.get("device_id"), answer.get("business_id"), answer.get("role"))
    if said != (token.device_id, token.business_id, token.role):
        raise AccountError("Orvel's answer couldn't be checked. Try again later.")
    return Enrolment(token, private, public_key)


def save_enrolment(user, enrolment: Enrolment, password: str | None = None) -> None:
    """Keep the device (key locked under `password`, or the lock already
    made at sign-in) and apply the token's role."""
    token = enrolment.token
    state = device_state(user.pk)
    lock = _lock(user.pk, password, enrolment.private) if password else state.get("lock")
    state = {
        "device_id": token.device_id,
        "member_id": token.member_id,
        "public_key": enrolment.public_key,
        "lock": lock,
        "token": token.raw,
        "last_sync": _now().isoformat(),
    }
    _save_state(user.pk, state)
    note_time(reset=True)
    _hold(user.pk, enrolment.private, token.business_id, wake=False)
    _link_member(user, token.member_id)
    apply_role(user, token.role)


def _link_member(user, member_id: str) -> None:
    """Remember which member this person is (core.User.orvel_member_id), so
    the Users page can act on their number. Only when not linked yet; in team
    mode only a login that may write it (an Owner's) can."""
    from django.db import DatabaseError

    if not member_id or user.orvel_member_id:
        return
    try:
        with transaction.atomic():
            user.orvel_member_id = member_id
            user.save(update_fields=["orvel_member_id", "updated_at"])
    except DatabaseError:  # someone else has it, or this login can't write it
        user.orvel_member_id = ""
        log.info("Couldn't link %s to their Orvel member", user.pk)


def enrol(user, member_number: str, password: str | None = None) -> Token:
    """First sign-in on this computer: enrol with the person's member number.
    Without `password`, the key made at sign-in (held in memory) is used."""
    private = _held_key(user.pk)
    if private is None or password:
        if not password:
            raise AccountError("Type your password too.")
        if not user.check_password(password):
            raise AccountError("That password isn't right.")
        private = None
    enrolment = register(member_number, private)
    if enrolment.token.business_id != business_id():
        raise AccountError("That member number belongs to another business.")
    save_enrolment(user, enrolment, password)
    _audit(user, "enrolled this computer")
    return enrolment.token


# --- syncing --------------------------------------------------------------------------


def refresh(user_id, *, bid: str | None = None) -> Token:
    """Get a fresh token with the held device key. Raises Offline, Revoked
    or AccountError; on "revoked" the person is signed out here first."""
    state = device_state(user_id)
    private = _held_key(user_id)
    if not state.get("device_id") or private is None:
        raise AccountError("Sign in again to check your account.")
    device_id = state["device_id"]
    code, answer = _call("GET", "/v1/challenge")
    nonce = answer.get("nonce", "")
    if code != 200 or not nonce:
        raise Offline("Orvel's account server isn't answering right now. Try again later.")
    code, answer = _call(
        "POST",
        "/v1/tokens",
        {
            "device_id": device_id,
            "nonce": nonce,
            "signature": account_tokens.sign_challenge(private, device_id, nonce),
        },
    )
    if code == 403 or code == 404:  # revoked, or the device was removed (not_found)
        revoke(user_id)
        raise Revoked("Your Orvel member number was switched off.")
    if code == 429:
        raise Offline("Orvel is busy. It will check your account again soon.")
    if code != 200:  # 401 bad_challenge or bad_signature
        raise AccountError("Orvel couldn't check your account just now. Try again later.")
    token = _verified(answer.get("token", ""))
    expected = bid if bid is not None else business_id()
    if token.device_id != device_id or (expected and token.business_id != expected):
        raise AccountError("Orvel's answer was for another computer.")
    state.update(token=token.raw, last_sync=_now().isoformat(), member_id=token.member_id)
    _save_state(user_id, state)
    note_time(reset=True)
    from core import team

    if team.is_on():
        return token  # roles there follow the Owner's sync (core.accounts.sync_orvel_members)
    from core.models import User

    user = User.objects.filter(pk=user_id).first()
    if user is not None:
        apply_role(user, token.role)
    return token


def _due(state: dict, now: datetime) -> bool:
    try:
        last = datetime.fromisoformat(state.get("last_sync", "")).astimezone(UTC)
    except ValueError:
        return True
    return now - last >= SYNC_EVERY or now < last


def refresh_due(now: datetime | None = None) -> list[str]:
    """For the desktop loop: refresh everyone signed in here whose token is
    4 hours old (or who just signed in). Returns what happened, for the log."""
    if not is_on():
        return []
    now = now or _now()
    idle = team_login._idle_limit()
    with _held_lock:
        people = [
            (uid, h) for uid, h in _held.items() if time.monotonic() - h.used <= idle or h.wake
        ]
        for uid in [u for u, h in _held.items() if time.monotonic() - h.used > idle]:
            del _held[uid]
    done = []
    for user_id, held in people:
        state = device_state(user_id)
        if not state.get("device_id") or not (held.wake or _due(state, now)):
            continue
        held.wake = False
        try:
            token = refresh(user_id, bid=held.business_id)
            done.append(f"{user_id}: synced")
            if token.role == "owner":  # an Owner's app also applies the server's
                from core import accounts  # revocations and roles to everyone here

                done.extend(f"{user_id}: {line}" for line in accounts.sync_orvel_members(user_id))
        except Revoked:
            done.append(f"{user_id}: revoked")
        except AccountError as error:
            done.append(f"{user_id}: {error}")
    note_time(now)
    return done


# --- roles and revocation -------------------------------------------------------------


def apply_role(user, role_name: str) -> bool:
    """Make the local role match the token's, outside team mode. Never
    demotes the last Owner (the server keeps that rule too)."""
    from core import team
    from core.roles import Role, assign_role, get_role

    if team.is_on():  # only the Owner's app may change roles there (step 4)
        return False
    role = {"owner": Role.OWNER, "manager": Role.MANAGER, "staff": Role.STAFF}.get(role_name)
    current = get_role(user)
    if role is None or current == role or user.is_superuser:
        return False
    if current == Role.OWNER:
        from core.accounts import is_last_owner

        if is_last_owner(user):
            log.warning("Orvel account says %s isn't an Owner; kept as the last Owner", user.pk)
            return False
    with transaction.atomic():
        assign_role(user, role)
        _audit(user, f"role set to {role.name.title()} by Orvel account")
    return True


def revoke(user_id) -> None:
    """The server says this person's number or device is switched off."""
    state = device_state(user_id)
    _save_state(user_id, {"revoked": True, "member_id": state.get("member_id", "")})
    _drop(user_id)
    from core import team, user_keys

    user_keys.forget_user(user_id)
    team_login.forget_user(user_id)
    if team.is_on():
        return  # the Owner's app switches the database login off (step 4)
    from core.models import User

    user = User.objects.filter(pk=user_id, is_active=True).first()
    if user is not None:
        from core.accounts import is_last_owner

        if is_last_owner(user):
            log.warning("Orvel account revoked the last Owner %s; kept active", user_id)
            return
        user.is_active = False
        user.save(update_fields=["is_active", "updated_at"])
        _audit(user, "switched off: Orvel member number revoked")


def _audit(user, what: str) -> None:
    from core import audit

    try:
        audit.record("update", user, changes={"orvel_account": [None, what]})
    except Exception:  # an audit failure mustn't stop a sync
        log.exception("Couldn't record %s", what)


def password_changed(user, password: str) -> None:
    """After a password change: lock the device key under the new password if
    it's open here; otherwise it can't be opened again, so it's forgotten and
    the person enrols again with their member number."""
    state = device_state(user.pk)
    if not state or state.get("revoked"):
        return
    private = _held_key(user.pk)

    def apply():
        if private is not None and state.get("lock"):
            state["lock"] = _lock(user.pk, password, private)
            _save_state(user.pk, state)
        else:
            forget_device(user.pk)

    transaction.on_commit(apply)
