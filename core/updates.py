"""Tells a desktop install when a newer Orvel exists.

Once a day the desktop app (`desktop.launcher.keep_updates_checked`) asks
`SUITE_UPDATE_URL` for `version.json` (written by website/build.py) and keeps
the answer in `SUITE_UPDATE_STATE`, a file in the data folder. The request
carries nothing about the install or the business: no query string, no ids,
and a User-Agent that is just "Orvel".

Pages only ever read that file (`available`); requests never wait for the
network, except the "Check now" button. An empty `SUITE_UPDATE_URL` (servers,
Docker, tests) means no checks at all.
"""

import json
import logging
import os
import re
import sys
import tempfile
import threading
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

from django.conf import settings

from core.roles import Role, has_role
from suite import __version__

log = logging.getLogger(__name__)

CHECK_EVERY = timedelta(hours=24)
RETRY_AFTER = timedelta(hours=1)
TIMEOUT = 10  # seconds
MAX_BYTES = 10 * 1024
SITE = "https://orvel.ariv24.com/"
_VERSION = re.compile(r"[0-9]+(\.[0-9]+){1,3}")

_lock = threading.Lock()  # the background thread and the Updates page both write
_cache: tuple = (None, {})  # (which file, its mtime and size) -> what it holds


def _url() -> str:
    return getattr(settings, "SUITE_UPDATE_URL", "") or ""


def _path() -> Path:
    return Path(settings.SUITE_UPDATE_STATE)


def state() -> dict:
    """What's saved: enabled, checked_at, version, url, failed_at (any may be
    missing). Read again only when the file changes."""
    global _cache
    path = _path()
    try:
        info = path.stat()
        key = (str(path), info.st_mtime_ns, info.st_size)
        if _cache[0] != key:
            found = json.loads(path.read_text(encoding="utf-8"))
            _cache = (key, found if isinstance(found, dict) else {})
    except (OSError, ValueError):
        return {}
    return dict(_cache[1])


def _save(**changes) -> None:
    global _cache
    path = _path()
    with _lock:
        data = {**state(), **changes}
        path.parent.mkdir(parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                json.dump(data, out)
            os.replace(temporary, path)
        finally:
            Path(temporary).unlink(missing_ok=True)
        _cache = (None, {})


def is_on() -> bool:
    return bool(_url()) and state().get("enabled", True) is not False


def set_enabled(enabled: bool) -> None:
    _save(enabled=bool(enabled))


def _time(value) -> datetime | None:
    try:
        found = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return found if found.tzinfo else None


def checked_at() -> datetime | None:
    """When the server last answered."""
    return _time(state().get("checked_at"))


def _recent(value, span: timedelta) -> bool:
    when = _time(value)
    # A time in the future (the clock was changed) doesn't count.
    return when is not None and timedelta(0) <= datetime.now(UTC) - when < span


def _numbers(version) -> tuple[int, ...] | None:
    if not isinstance(version, str) or len(version) > 40 or not _VERSION.fullmatch(version):
        return None
    return tuple(int(part) for part in version.split("."))


def _safe_url(url) -> str:
    return url if isinstance(url, str) and url.startswith(SITE) else SITE


def _fetch() -> dict:
    from core.orvel_account import _ssl_context

    request = urllib.request.Request(_url(), headers={"User-Agent": "Orvel"})  # noqa: S310
    with urllib.request.urlopen(  # noqa: S310 (Orvel's https URL, from settings)
        request, timeout=TIMEOUT, context=_ssl_context()
    ) as response:
        body = response.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise ValueError("the answer is too large")
    found = json.loads(body)
    if not isinstance(found, dict):
        raise ValueError("no version number in the answer")
    newest = found.get("version")
    if sys.platform == "win32" and "windows" in found:  # held on an older installer
        newest = found["windows"]
    if _numbers(newest) is None:
        raise ValueError("no version number in the answer")
    return {"version": newest, "url": _safe_url(found.get("url"))}


def check(force: bool = False) -> bool | None:
    """Ask for the newest version if it's time (or `force`). True: answered;
    False: it failed (never raises); None: nothing to do."""
    try:
        if not is_on():
            return None
        saved = state()
        if not force and (
            _recent(saved.get("checked_at"), CHECK_EVERY)
            or _recent(saved.get("failed_at"), RETRY_AFTER)
        ):
            return None
        try:
            found = _fetch()
        except Exception as error:
            log.info("Couldn't check for a newer version: %s", error)
            _save(failed_at=datetime.now(UTC).isoformat())
            return False
        _save(**found, checked_at=datetime.now(UTC).isoformat(), failed_at=None)
        return True
    except Exception as error:  # e.g. the data folder can't be written
        log.info("Couldn't check for a newer version: %s", error)
        return False


def available() -> dict | None:
    """{"version", "url"} when the last answer is newer than this app."""
    if not _url():
        return None
    saved = state()
    newest, current = _numbers(saved.get("version")), _numbers(__version__)
    if newest is None or current is None:
        return None
    width = max(len(newest), len(current))  # 1.2 and 1.2.0 are the same
    if newest + (0,) * (width - len(newest)) <= current + (0,) * (width - len(current)):
        return None
    return {"version": saved["version"], "url": _safe_url(saved.get("url"))}


def banner(request) -> dict:
    """Context processor: the newer version, for Owners and Managers."""
    found = available()
    user = getattr(request, "user", None)
    if not found or not user or not has_role(user, Role.MANAGER):
        return {}
    return {"orvel_update": found}
