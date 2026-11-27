"""One running copy of the app per data folder (from Orvin).

The first copy takes an operating-system lock on `instance.lock` in the data
folder and holds it until it exits; the system releases it even after a
crash, so a stale lock can't block the next start. Once its server is up it
writes `instance.json` (port and a random token) next to the lock.

A second copy that can't take the lock reads `instance.json`, asks the first
copy to bring its window to the front, and quits. Copies with different data
folders (tests, a second business) don't interfere.
"""

import contextlib
import json
import os
import secrets
import time
import urllib.error
import urllib.request

LOCK_NAME = "instance.lock"
INFO_NAME = "instance.json"
FOCUS_PATH = "/_app/focus"
TOKEN_HEADER = "X-Instance-Token"  # noqa: S105 (a header name)


class InstanceLock:
    def __init__(self, data_dir):
        self.data_dir = str(data_dir)
        self.path = os.path.join(self.data_dir, LOCK_NAME)
        self._handle = None

    def acquire(self) -> bool:
        """True if this process is now the running copy for the data folder."""
        os.makedirs(self.data_dir, exist_ok=True)
        handle = open(self.path, "a+")  # noqa: SIM115 (held open for the life of the process)
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self._handle = handle
        remove_info(self.data_dir)  # whatever a previous run left is stale
        return True

    def release(self) -> None:
        if self._handle is not None:
            self._handle.close()
            self._handle = None


def write_info(data_dir, port, token) -> None:
    path = os.path.join(str(data_dir), INFO_NAME)
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump({"port": port, "token": token, "pid": os.getpid()}, handle)
    with contextlib.suppress(OSError):
        os.chmod(temporary, 0o600)
    os.replace(temporary, path)


def remove_info(data_dir) -> None:
    with contextlib.suppress(OSError):
        os.remove(os.path.join(str(data_dir), INFO_NAME))


def _read_info(data_dir):
    try:
        with open(os.path.join(str(data_dir), INFO_NAME), encoding="utf-8") as handle:
            info = json.load(handle)
        return int(info["port"]), str(info["token"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def ask_running_copy_to_focus(data_dir, wait_seconds=20) -> bool:
    """Ask the copy holding the lock to come to the front. Waits while it is
    still starting. True once it has answered."""
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        info = _read_info(data_dir)
        if info:
            port, token = info
            request = urllib.request.Request(  # noqa: S310 (always http://127.0.0.1)
                f"http://127.0.0.1:{port}{FOCUS_PATH}",
                data=b"",
                method="POST",
                headers={TOKEN_HEADER: token},
            )
            try:
                with urllib.request.urlopen(request, timeout=3) as response:  # noqa: S310
                    if response.status == 204:
                        return True
            except (OSError, urllib.error.HTTPError):
                pass
        time.sleep(0.25)
    return False


def new_token() -> str:
    return secrets.token_urlsafe(24)


class FocusEndpoint:
    """WSGI wrapper answering POST /_app/focus from another copy of the app.

    It sits in front of Django so sign-in and setup checks don't get in the
    way. The token, readable only from the data folder, keeps web pages from
    triggering it. `handler` is set once the launcher knows how this copy is
    shown (window, browser, none)."""

    def __init__(self, app, token):
        self.app = app
        self.token = token
        self.handler = None

    def __call__(self, environ, start_response):
        if environ.get("PATH_INFO") != FOCUS_PATH:
            return self.app(environ, start_response)
        given = environ.get("HTTP_" + TOKEN_HEADER.upper().replace("-", "_"), "")
        if environ.get("REQUEST_METHOD") != "POST" or not secrets.compare_digest(given, self.token):
            start_response("403 Forbidden", [("Content-Type", "text/plain")])
            return [b""]
        if self.handler is not None:
            # Bringing a window forward must never break the server.
            with contextlib.suppress(Exception):
                self.handler()
        start_response("204 No Content", [])
        return [b""]
