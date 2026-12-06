# PyInstaller build of the desktop app. From the project root:
#
#     .venv/bin/pyinstaller desktop/business_suite.spec --noconfirm
#
# Output: dist/Orvel.app on macOS, dist/Orvel/Orvel.exe
# on Windows. PyInstaller builds for the system it runs on, so each system is
# built on its own CI runner (.github/workflows/desktop.yml).
import os
import sys

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))  # noqa: F821 (set by PyInstaller)
sys.path.insert(0, ROOT)
from suite import APP_NAME, __version__  # noqa: E402

APPS = ["suite", "core", "contacts", "dbaudit", "filestore", "guide", "modules", "plugins", "desktop"]

# Django finds apps, middleware, URLs, template tags and migrations by name
# at run time, so PyInstaller can't see them by following imports.
hiddenimports = []
for package in [*APPS, "django", "axes", "whitenoise", "waitress", "webview", "argon2",
                "reportlab", "openpyxl", "defusedxml", "PIL", "platformdirs",
                "dj_database_url", "uharfbuzz",
                # Team mode (core.team): Postgres, certificate authorities.
                "django.db.backends.postgresql", "psycopg", "psycopg_binary", "certifi",
                "cryptography"]:
    hiddenimports += collect_submodules(package)
hiddenimports = [
    name for name in hiddenimports
    if not name.startswith((
        "django.contrib.gis", "django.contrib.postgres",
        "django.db.backends.mysql", "django.db.backends.oracle", "desktop.tests",
    ))
    and ".tests" not in name
]

# Files read from disk at run time: templates and static files next to the
# code, as in the source tree. English only for Django's own translations.
datas = [
    (os.path.join(ROOT, "templates"), "templates"),
    (os.path.join(ROOT, "static"), "static"),
]
for folder, _dirs, _files in os.walk(ROOT):
    relative = os.path.relpath(folder, ROOT)
    top = relative.split(os.sep)[0]
    if top in APPS and os.path.basename(folder) in ("templates", "fonts", "account_keys"):
        datas.append((folder, relative))
datas += [
    (source, dest) for source, dest in collect_data_files("django")
    if os.sep + "locale" + os.sep not in source
    or os.sep + os.path.join("locale", "en") + os.sep in source
]
for package in ("axes", "webview", "reportlab", "certifi"):
    datas += collect_data_files(package)

icon_file = "business-suite.ico" if sys.platform.startswith("win") else "business-suite.icns"

analysis = Analysis(  # noqa: F821
    [os.path.join(ROOT, "desktop", "launcher.py")],
    pathex=[ROOT],
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["psycopg2", "pytest", "tkinter", "PyInstaller", "pip"],
    noarchive=False,
)
pyz = PYZ(analysis.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name=APP_NAME,
    icon=os.path.join(ROOT, "desktop", "icons", icon_file),
    console=False,  # no terminal window; problems go to app.log in the data folder
    upx=False,
)
bundle = COLLECT(exe, analysis.binaries, analysis.datas, name=APP_NAME, upx=False)  # noqa: F821

if sys.platform == "darwin":
    app = BUNDLE(  # noqa: F821
        bundle,
        name=f"{APP_NAME}.app",
        icon=os.path.join(ROOT, "desktop", "icons", "business-suite.icns"),
        # From before the app was called Orvel; kept so macOS sees the same app.
        bundle_identifier="org.businesssuite.desktop",
        version=__version__,
        info_plist={
            "CFBundleDisplayName": APP_NAME,
            "CFBundleShortVersionString": __version__,
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "11.0",
        },
    )
