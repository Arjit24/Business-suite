"""Where the desktop app keeps its data, and remembering the owner's choice.

On first start the app asks where to keep its data: the standard folder for
this computer, or one the owner picks (an external drive, a folder that is
backed up). The choice is saved in a small file in the system's settings
folder (`location.json`), never inside the data folder itself, so the app
can find the data folder before opening it.

SUITE_DATA_DIR, when set, always wins (tests, a portable copy).
"""

import json
import os
from pathlib import Path

import platformdirs

from suite.paths import APP_NAME, DATA_DIR_ENV

POINTER = "location.json"
# Folders kept in sync by these services can corrupt an open database.
SYNCED = (
    "dropbox",
    "google drive",
    "googledrive",
    "onedrive",
    "mobile documents",
    "icloud",
    "box sync",
    "pcloud",
)


def default_dir() -> Path:
    return platformdirs.user_data_path(APP_NAME, appauthor=False)


def pointer_path() -> Path:
    return platformdirs.user_config_path(APP_NAME, appauthor=False) / POINTER


def remembered() -> Path | None:
    """The folder chosen earlier, or None if there was no choice yet."""
    try:
        data = json.loads(pointer_path().read_text(encoding="utf-8"))
        return Path(data["data_dir"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def remember(folder: Path) -> None:
    path = pointer_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps({"data_dir": str(folder)}), encoding="utf-8")
    os.replace(temporary, path)


def has_data(folder: Path) -> bool:
    return (folder / "db.sqlite3").is_file()


def needs_choice() -> bool:
    """True on a first start: nothing chosen yet, no override, no existing data."""
    if os.environ.get(DATA_DIR_ENV) or remembered() is not None:
        return False
    return not has_data(default_dir())


def problem_with(folder: Path) -> str:
    """Why this folder is a bad place for the data, or "" if it's fine."""
    lowered = str(folder).lower()
    if any(name in lowered for name in SYNCED):
        return (
            "This folder is kept in sync by a cloud service, which can damage the database "
            "while the app is open. Choose a folder outside it, and use Backup to keep copies "
            "in the cloud instead."
        )
    try:
        folder.mkdir(parents=True, exist_ok=True)
        probe = folder / ".write-test"
        probe.write_text("ok")
        probe.unlink()
    except OSError:
        return "The app can't write to this folder. Choose another one."
    return ""


def choose(folder: Path | None) -> Path:
    """Use `folder` (or the standard one) from now on. Raises ValueError with
    a message to show if it can't be used."""
    folder = Path(folder).expanduser() if folder else default_dir()
    if folder != default_dir() and not folder.name.lower().startswith("business"):
        folder = folder / APP_NAME  # keep the app's files together in its own folder
    problem = problem_with(folder)
    if problem:
        raise ValueError(problem)
    remember(folder)
    return folder


def apply() -> Path:
    """Point the app at its data folder (sets SUITE_DATA_DIR) and return it."""
    if os.environ.get(DATA_DIR_ENV):
        return Path(os.environ[DATA_DIR_ENV]).expanduser()
    folder = remembered() or default_dir()
    os.environ[DATA_DIR_ENV] = str(folder)
    return folder
