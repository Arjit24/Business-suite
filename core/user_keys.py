"""Each person's own key pair, for data sealed so only certain people open it.

Every person has an X25519 key pair (core.models.UserKey). Anything can be
sealed to a person with their public key without them being there (an Owner
sharing People's HR key with a new Manager). The private half is stored only
locked (KeyWrap): AES-GCM under an Argon2id key from the person's password,
and for Owners also under their recovery key.

At sign-in (`unlock`) the private key is opened with the typed password and
held in this process's memory for the session (`Held`, found through a random
token in the session, like core.team_login): never on disk, never in the
session itself. Restarting the app forgets it; on a single computer, where
the session outlives a restart, the person types their password again on the
unlock page (Settings → Unlock).

Password events (core.accounts) keep the locks in step:

- Changing your own password: the key is locked again under the new one.
- A reset (temporary password, emailed link) or a password changed outside
  Orvel: the old key can't be opened, so it is *retired* and a new one made.
  Nothing sealed to the old key is lost: it opens again with the old password
  (unlock page) or an Owner's recovery key, and anyone who can open the data
  re-seals it to the new key.
- The recovery key opens the key, which is then locked under the new password.

After each of these, `sync` calls the "keys.sync" hook, so modules re-seal
what they keep for people with the keys of whoever is signed in.
"""

import base64
import contextlib
import contextvars
import re
import secrets
import threading
import time
from dataclasses import dataclass, field

from django.db import transaction
from django.utils import timezone

from core import team_login
from core.models import KeyWrap, UserKey

SESSION_KEY = "_user_keys"  # the session's token for its Held keys (never the keys)
PASSWORD, RECOVERY = KeyWrap.Kind.PASSWORD.value, KeyWrap.Kind.RECOVERY.value
OLD_KEYS_TRIED = 5  # retired keys an old password is tried on, newest first


class CantOpen(ValueError):
    """The key is wrong or the data was changed."""


# --- encryption ------------------------------------------------------------------


def new_secret() -> bytes:
    """A new random 256-bit key."""
    return secrets.token_bytes(32)


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _unb64(text: str) -> bytes:
    try:
        return base64.b64decode(text or "", validate=True)
    except ValueError as error:
        raise CantOpen("Not something Orvel encrypted.") from error


def encrypt_bytes(key: bytes, plain: bytes, context: str) -> bytes:
    """AES-256-GCM; `context` (what and whose) is bound in, so encrypted
    data can't be moved to another record."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = secrets.token_bytes(12)
    return nonce + AESGCM(key).encrypt(nonce, plain, context.encode())


def decrypt_bytes(key: bytes, data: bytes, context: str) -> bytes:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    try:
        return AESGCM(key).decrypt(data[:12], data[12:], context.encode())
    except (InvalidTag, ValueError) as error:
        raise CantOpen("Wrong key, or the data was changed.") from error


def encrypt(key: bytes, plain: bytes, context: str) -> str:
    return _b64(encrypt_bytes(key, plain, context))


def decrypt(key: bytes, data: str, context: str) -> bytes:
    return decrypt_bytes(key, _unb64(data), context)


def _kek(shared: bytes, ephemeral: bytes, recipient: bytes, context: str) -> bytes:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    info = b"orvel-seal:" + context.encode() + ephemeral + recipient
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(shared)


def seal(public_key: str, plain: bytes, context: str) -> str:
    """Encrypt `plain` so only the holder of the private half of `public_key`
    opens it (X25519 with a throwaway key, HKDF-SHA256, AES-GCM)."""
    from cryptography.hazmat.primitives.asymmetric.x25519 import (
        X25519PrivateKey,
        X25519PublicKey,
    )

    recipient = _unb64(public_key)
    ephemeral = X25519PrivateKey.generate()
    mine = ephemeral.public_key().public_bytes_raw()
    shared = ephemeral.exchange(X25519PublicKey.from_public_bytes(recipient))
    return _b64(mine + encrypt_bytes(_kek(shared, mine, recipient, context), plain, context))


def open_sealed(private: bytes, data: str, context: str) -> bytes:
    from cryptography.hazmat.primitives.asymmetric.x25519 import (
        X25519PrivateKey,
        X25519PublicKey,
    )

    raw = _unb64(data)
    if len(raw) < 32 + 12 + 16:
        raise CantOpen("Not something Orvel sealed.")
    key = X25519PrivateKey.from_private_bytes(private)
    mine = key.public_key().public_bytes_raw()
    shared = key.exchange(X25519PublicKey.from_public_bytes(raw[:32]))
    return decrypt_bytes(_kek(shared, raw[:32], mine, context), raw[32:], context)


# --- locking private keys under a password ----------------------------------------


def _recovery_text(secret: str) -> str:
    """Recovery keys are typed in many ways: compare letters and digits only."""
    return re.sub(r"[^0-9A-Z]", "", (secret or "").upper())


def _wrap_key(secret: str, kdf: dict) -> bytes:
    return team_login.derive_bytes(
        secret,
        kdf["salt"],
        time_cost=kdf["time_cost"],
        memory_cost=kdf["memory_cost"],
        parallelism=kdf["parallelism"],
    )


def _context(kind: str, key: UserKey) -> str:
    return f"orvel-user-key:{kind}:{key.pk}"


def _lock(key: UserKey, kind: str, secret: str, private: bytes) -> None:
    if kind == RECOVERY:
        secret = _recovery_text(secret)
    kdf = {"salt": team_login.new_salt(), **team_login.kdf_params()}
    data = encrypt(_wrap_key(secret, kdf), private, _context(kind, key))
    KeyWrap.objects.update_or_create(key=key, kind=kind, defaults={"kdf": kdf, "data": data})


def _open(key: UserKey, kind: str, secret: str) -> bytes | None:
    if kind == RECOVERY:
        secret = _recovery_text(secret)
    wrap = next((w for w in key.wraps.all() if w.kind == kind), None)
    if wrap is None or not secret:
        return None
    try:
        return decrypt(_wrap_key(secret, wrap.kdf), wrap.data, _context(kind, key))
    except (CantOpen, KeyError, TypeError, ValueError):
        return None


def current_key(user) -> UserKey | None:
    return UserKey.objects.filter(user=user, retired_at=None).first()


def _make(user, password: str) -> tuple[UserKey, bytes]:
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

    private = X25519PrivateKey.generate()
    key = UserKey.objects.create(
        user=user, public_key=_b64(private.public_key().public_bytes_raw())
    )
    raw = private.private_bytes_raw()
    _lock(key, PASSWORD, password, raw)
    return key, raw


def _retire(key: UserKey) -> None:
    key.retired_at = timezone.now()
    key.save(update_fields=["retired_at", "updated_at"])


def has_recovery_lock(user) -> bool:
    """Does this person's recovery key open their current key?"""
    return KeyWrap.objects.filter(key__user=user, key__retired_at=None, kind=RECOVERY).exists()


def locked_to_old_keys(user) -> bool:
    """Has this person retired keys (after a reset) that might still hold something?"""
    return UserKey.objects.filter(user=user, retired_at__isnull=False).exists()


# --- held in memory for the session ------------------------------------------------


@dataclass(eq=False)
class Held:
    """One person's opened private keys. Never pickled, logged or saved."""

    user_id: str
    keys: dict = field(default_factory=dict, repr=False)  # UserKey id (str) → private bytes
    used: float = field(default_factory=time.monotonic)


_held: dict[str, Held] = {}
_held_lock = threading.Lock()
_current: contextvars.ContextVar = contextvars.ContextVar("orvel_user_keys", default=None)


def _idle_limit() -> float:
    return team_login._idle_limit()


def _find(token: str | None) -> Held | None:
    if not token:
        return None
    with _held_lock:
        found = _held.get(token)
        if found is None:
            return None
        if time.monotonic() - found.used > _idle_limit():
            del _held[token]
            return None
        found.used = time.monotonic()
        return found


def _hold(session, user, keys: dict) -> Held:
    held = _find(session.get(SESSION_KEY))
    if held is not None and held.user_id == str(user.pk):
        held.keys.update(keys)
        return held
    held = Held(str(user.pk), dict(keys))
    token = secrets.token_urlsafe(32)
    with _held_lock:
        now = time.monotonic()
        for old in [t for t, h in _held.items() if now - h.used > _idle_limit()]:
            del _held[old]
        _held[token] = held
    session[SESSION_KEY] = token
    return held


def current() -> Held | None:
    """The keys held for the person this request (or `using` block) is for."""
    return _current.get()


def private_keys(user=None) -> dict:
    """{UserKey id: private key bytes} opened for the current person (only
    if it is `user`, when given)."""
    held = _current.get()
    if held is None or (user is not None and held.user_id != str(user.pk)):
        return {}
    return dict(held.keys)


@contextlib.contextmanager
def using(held: Held | None):
    """Act with these keys (a sign-in, a recovery, a test) for the block."""
    token = _current.set(held)
    try:
        yield held
    finally:
        _current.reset(token)


def forget(token: str | None) -> None:
    with _held_lock:
        _held.pop(token or "", None)


def forget_user(user_id) -> None:
    """Drop someone's opened keys everywhere on this install."""
    with _held_lock:
        for token in [t for t, h in _held.items() if h.user_id == str(user_id)]:
            del _held[token]


def forget_all() -> None:
    with _held_lock:
        _held.clear()


class UserKeysMiddleware:
    """Make the signed-in person's opened keys available to this request.
    Goes after AuthenticationMiddleware."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        session = getattr(request, "session", None)
        held = _find(session.get(SESSION_KEY)) if session is not None else None
        # Half way through signing in (two-step code still to come), or someone else.
        if held is not None and str(session.get("_auth_user_id") or "") != held.user_id:
            held = None
        with using(held):
            return self.get_response(request)


def on_logout(sender, request=None, **kwargs) -> None:
    if request is not None and hasattr(request, "session"):
        forget(request.session.get(SESSION_KEY))


# --- what happens at sign-in and when passwords change -------------------------------


def sync(user=None, held: Held | None = None) -> None:
    """Let modules re-seal what they keep for people ("keys.sync"), with
    `held` or the keys of whoever is signed in."""
    from core import hooks

    with using(held) if held is not None else contextlib.nullcontext():
        hooks.collect("keys.sync", user=user)


def unlock(request, user, password: str, *, old: bool = False) -> Held | None:
    """Open this person's keys with their password (already checked) and
    hold them for the session; then let modules catch up (`sync`).

    The first time, a key pair is made. A current key the password doesn't
    open (it was changed outside Orvel) is retired and a new one made. With
    `old`, `password` is an old password: only retired keys are tried, and
    nothing is made or retired; None when it opens none of them."""
    opened = {}
    with transaction.atomic():
        keys = UserKey.objects.filter(user=user).prefetch_related("wraps")
        if old:
            retired = [k for k in keys if k.retired_at is not None][:OLD_KEYS_TRIED]
            for key in retired:
                private = _open(key, PASSWORD, password)
                if private is not None:
                    opened[str(key.pk)] = private
        else:
            key = next((k for k in keys if k.retired_at is None), None)
            private = _open(key, PASSWORD, password) if key is not None else None
            if key is not None and private is None:
                _retire(key)
            if private is None:
                key, private = _make(user, password)
            opened[str(key.pk)] = private
    if old and not opened:
        return None
    held = _hold(request.session, user, opened)
    sync(user, held)
    return held


def password_changed(user, password: str, *, private: bytes | None = None) -> tuple[bytes, bool]:
    """After `user`'s password became `password`: lock their current key
    under it, when it's open (`private`, or held for them in this request);
    otherwise retire it and make a new one. Returns (the current private
    key, whether a new one was made). Call `sync(user)` after a new one."""
    key = current_key(user)
    if key is not None and private is None:
        private = private_keys(user).get(str(key.pk))
    if key is not None and private is not None:
        _lock(key, PASSWORD, password, private)
        return private, False
    if key is not None:
        _retire(key)
    _key, private = _make(user, password)
    forget_user(user.pk)
    return private, True


def lock_with_recovery(user, recovery_key: str, *, private: bytes | None = None) -> bool:
    """Lock an Owner's current key under their new recovery key too. False
    (and any lock under the old one removed) when the key isn't open here."""
    key = current_key(user)
    if key is None:
        return False
    private = private or private_keys(user).get(str(key.pk))
    if private is None:
        KeyWrap.objects.filter(key=key, kind=RECOVERY).delete()
        return False
    _lock(key, RECOVERY, recovery_key, private)
    return True


def open_with_recovery(user, recovery_key: str) -> dict:
    """{UserKey id: private key} for every key of this person (current and
    retired) that the recovery key opens."""
    opened = {}
    for key in UserKey.objects.filter(user=user).prefetch_related("wraps"):
        private = _open(key, RECOVERY, recovery_key)
        if private is not None:
            opened[str(key.pk)] = private
    return opened
