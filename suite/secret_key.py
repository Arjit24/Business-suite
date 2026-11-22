"""Load Django's SECRET_KEY from the environment, or from a file in the data folder.

On first run the key is generated and written to <data>/secret_key, readable
by the owner only. It is never stored in the repository.
"""

import os
import secrets
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

SECRET_KEY_ENV = "SUITE_SECRET_KEY"  # noqa: S105 (variable name, not a key)
SECRET_KEY_FILE = "secret_key"  # noqa: S105 (file name, not a key)
_MIN_LENGTH = 50


def load_or_create_secret_key(data_dir: Path) -> str:
    env_key = os.environ.get(SECRET_KEY_ENV)
    if env_key:
        return env_key

    path = data_dir / SECRET_KEY_FILE
    if path.exists():
        return _read_key(path)

    # Write the full key to a private temp file, then hard-link it into place.
    # The link fails if the file already exists, so when two processes start at
    # once, exactly one key wins, and nobody can read a half-written file.
    key = secrets.token_urlsafe(64)
    tmp = data_dir / f".{SECRET_KEY_FILE}.{os.getpid()}.{secrets.token_hex(4)}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(key)
        try:
            os.link(tmp, path)
        except FileExistsError:
            return _read_key(path)
    finally:
        tmp.unlink(missing_ok=True)
    return key


def _read_key(path: Path) -> str:
    key = path.read_text(encoding="utf-8").strip()
    if len(key) < _MIN_LENGTH:
        raise ImproperlyConfigured(
            f"{path} is empty or too short. Delete it to generate a new key "
            "(this signs everyone out)."
        )
    return key
