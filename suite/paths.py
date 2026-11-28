"""Where the suite keeps its data: database, secret key and (later) uploads and backups.

The data folder is never inside the install folder, so updates and reinstalls
don't touch it. SUITE_DATA_DIR overrides the default (useful for Docker volumes,
portable installs and tests).
"""

import os
from pathlib import Path

import platformdirs

# The app was called Business Suite before 0.3.0. The folder keeps that name so
# existing data is found; never change it.
APP_NAME = "BusinessSuite"
DATA_DIR_ENV = "SUITE_DATA_DIR"


def data_dir() -> Path:
    """Return the data folder, creating it (owner-only on POSIX) if needed."""
    override = os.environ.get(DATA_DIR_ENV)
    if override:
        path = Path(override).expanduser().resolve()
    else:
        path = platformdirs.user_data_path(APP_NAME, appauthor=False)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path
