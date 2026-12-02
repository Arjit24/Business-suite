"""Team mode: the Owner's admin connection, kept on their computer encrypted.

The admin connection string (the database owner, with CREATEROLE) is needed
to migrate, to create or switch off people's logins and to reset passwords.
It is never stored in the clear: `team-admin.json` in the data folder holds
copies of it encrypted with AES-GCM under a key derived (Argon2id, its own
salt) from an Owner's password, and one under their recovery key. It is
unlocked when that Owner signs in on this computer and kept in memory with
their sign-in (core.team_login.Login.admin), never anywhere else.

When the Owner's password or recovery key changes while it is unlocked, the
copy is encrypted again under the new one; a copy that can no longer be
opened (password reset by someone else) is removed.
"""

import base64
import json
import os
import secrets
from pathlib import Path

from django.conf import settings

from core import team_login

FILE_NAME = "team-admin.json"
PASSWORD, RECOVERY = "password", "recovery"


def path() -> Path:
    return Path(settings.SUITE_TEAM_DIR) / FILE_NAME


def _name(username: str) -> str:
    return (username or "").strip().lower()


def _load() -> list[dict]:
    try:
        found = json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [w for w in found if isinstance(w, dict)] if isinstance(found, list) else []


def _save(wraps: list[dict]) -> None:
    target = path()
    if not wraps:
        target.unlink(missing_ok=True)
        return
    partial = target.with_suffix(".json.part")
    fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(wraps, handle, indent=2)
    os.replace(partial, target)


def _aad(kind: str, username: str) -> bytes:
    return f"orvel-team-admin:{kind}:{_name(username)}".encode()


def _key(secret: str, wrap: dict) -> bytes:
    return team_login.derive_bytes(
        secret,
        wrap["salt"],
        time_cost=wrap["time_cost"],
        memory_cost=wrap["memory_cost"],
        parallelism=wrap["parallelism"],
    )


def wrap(target, secret: str, *, username: str, kind: str = PASSWORD) -> None:
    """Save `target` (a core.team.Target) encrypted under `secret`."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    entry = {"kind": kind, "username": _name(username), "salt": team_login.new_salt()}
    entry.update(team_login.kdf_params())
    nonce = secrets.token_bytes(12)
    plain = json.dumps(
        {
            "host": target.host,
            "port": target.port,
            "name": target.name,
            "user": target.user,
            "password": target.password,
            "options": dict(target.options or {}),
        }
    ).encode()
    data = AESGCM(_key(secret, entry)).encrypt(nonce, plain, _aad(kind, username))
    entry["nonce"] = base64.b64encode(nonce).decode()
    entry["data"] = base64.b64encode(data).decode()
    wraps = [w for w in _load() if (w.get("kind"), w.get("username")) != (kind, _name(username))]
    _save([*wraps, entry])


def _find(username: str, kind: str) -> dict | None:
    return next(
        (w for w in _load() if w.get("kind") == kind and w.get("username") == _name(username)),
        None,
    )


def unwrap(secret: str, *, username: str, kind: str = PASSWORD):
    """The admin Target, or None if there's no copy for this person or the
    secret doesn't open it."""
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    from core.team import Target

    entry = _find(username, kind)
    if entry is None or not secret:
        return None
    try:
        plain = AESGCM(_key(secret, entry)).decrypt(
            base64.b64decode(entry["nonce"]),
            base64.b64decode(entry["data"]),
            _aad(kind, username),
        )
        found = json.loads(plain)
        return Target(
            found["host"],
            int(found["port"]),
            found["name"],
            found["user"],
            found["password"],
            found.get("options") or {},
        )
    except (InvalidTag, KeyError, ValueError, TypeError):
        return None


def has_wrap(username: str, kind: str = PASSWORD) -> bool:
    return _find(username, kind) is not None


def usernames(kind: str = PASSWORD) -> list[str]:
    return sorted({w.get("username", "") for w in _load() if w.get("kind") == kind})


def remove(username: str, kind: str | None = None) -> None:
    _save(
        [
            w
            for w in _load()
            if not (w.get("username") == _name(username) and kind in (None, w.get("kind")))
        ]
    )


def remove_all() -> None:
    path().unlink(missing_ok=True)
