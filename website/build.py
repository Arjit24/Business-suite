"""Build the download site into website/_build/ (a folder of static files).

    .venv/bin/python website/build.py [--downloads URL] [--source URL] [--accounts URL]
                                      [--windows-version X]

Fills in the version (suite.__version__) and the download links, writes
version.json (the desktop app reads it to tell people about updates), and
copies its own fonts (website/fonts/) and the icons and app icons from the
app's static folder, so the site, like the app, loads nothing from other
servers. Publish the
_build folder anywhere that serves files: Cloudflare Pages (.github/
workflows/publish.yml, see docs/PUBLISHING.md), GitHub Pages, any web server.

--downloads (or SUITE_DOWNLOAD_URL) is where the installers are served,
e.g. https://downloads.example.com: links become <it>/v<version>/<file>.
Without it they point to the GitHub release. --source (or
SUITE_SOURCE_URL) adds "Source code" and "All releases" links; leave it
empty while the repository is private, or visitors get a 404.
--accounts (or SUITE_ACCOUNTS_URL) is the Owner pages' address on the
accounts server, for the "Sign in" links (default accounts.ariv24.com).
"""

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "website"
OUT = SITE / "_build"
DEFAULT_REPO = "Arjit24/Business-suite"
PAGES = ("index.html", "help.html", "privacy.html")
ACCOUNTS_URL = "https://accounts.ariv24.com/"
# Where version.json sends the desktop app's "Download it" link (core.updates).
DOWNLOAD_PAGE = "https://orvel.ariv24.com/#download"


def downloads(
    version: str, base: str = "", repo: str = DEFAULT_REPO, windows_version: str = ""
) -> dict[str, str]:
    """Links to the installers the Desktop workflow makes for v<version>:
    under `base` when the files are hosted there, else on the GitHub release.
    `windows_version` keeps the Windows link on an older release while its
    installer for this one isn't built yet."""

    def folder(release: str) -> str:
        if base:
            return f"{base.rstrip('/')}/v{release}"
        return f"https://github.com/{repo}/releases/download/v{release}"

    windows = windows_version or version
    return {
        "windows_url": f"{folder(windows)}/Orvel-Setup-{windows}-windows.exe",
        "mac_arm_url": f"{folder(version)}/Orvel-{version}-macos-arm64.dmg",
        "mac_intel_url": f"{folder(version)}/Orvel-{version}-macos-intel.dmg",
    }


def source_links(source: str) -> str:
    if not source:
        return ""
    source = source.rstrip("/")
    return (
        f'\n        <a href="{source}">Source code</a>'
        f'\n        <a href="{source}/releases">All releases</a>'
    )


def build(
    *,
    downloads_url: str = "",
    source: str = "",
    version: str = "",
    accounts: str = "",
    windows_version: str = "",
    out: Path = OUT,
) -> Path:
    sys.path.insert(0, str(ROOT))
    from suite import __version__

    version = version or __version__
    values = {
        "version": version,
        **downloads(version, downloads_url, windows_version=windows_version),
        "source_links": source_links(source),
        "accounts_url": (accounts or ACCOUNTS_URL).rstrip("/") + "/",
    }
    pages = {}
    for name in PAGES:
        html = (SITE / name).read_text(encoding="utf-8")
        for key, value in values.items():
            html = html.replace("{{" + key + "}}", value)
        if "{{" in html:
            raise SystemExit(f"{name} has a placeholder build.py doesn't fill in")
        pages[name] = html
    css = (SITE / "site.css").read_text(encoding="utf-8")

    if out.exists():
        shutil.rmtree(out)
    (out / "img").mkdir(parents=True)
    for name, html in pages.items():
        (out / name).write_text(html, encoding="utf-8")
    (out / "site.css").write_text(css, encoding="utf-8")
    for picture in (SITE / "img").glob("*.jpg"):
        shutil.copy(picture, out / "img" / picture.name)
    shutil.copy(ROOT / "static/vendor/lucide/sprite.svg", out / "img/icons.svg")
    for size in (32, 180):
        shutil.copy(ROOT / f"static/suite/icon-{size}.png", out / f"img/icon-{size}.png")
    for mark in ("icon.svg", "mark.svg", "mark-live.svg"):
        shutil.copy(ROOT / "static/suite" / mark, out / "img" / mark)
    # the site's fonts and their licences (website/fonts/README.md)
    shutil.copytree(SITE / "fonts", out / "fonts", ignore=shutil.ignore_patterns("README.md"))
    shutil.copy(ROOT / "static/vendor/lucide/LICENSE", out / "img/icons-LICENSE.txt")
    latest = {"version": version, "url": DOWNLOAD_PAGE}
    if windows_version:  # its installer isn't ready: don't tell Windows users about this one
        latest["windows"] = windows_version
    (out / "version.json").write_text(json.dumps(latest) + "\n", encoding="utf-8")
    (out / ".nojekyll").write_text("")
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--downloads",
        default=os.environ.get("SUITE_DOWNLOAD_URL", ""),
        help="where the installers are served (default: the GitHub release)",
    )
    parser.add_argument(
        "--source",
        default=os.environ.get("SUITE_SOURCE_URL", ""),
        help="public source code URL for the footer (default: no link)",
    )
    parser.add_argument(
        "--version", default="", help="release to link to (default: this code's version)"
    )
    parser.add_argument(
        "--accounts",
        default=os.environ.get("SUITE_ACCOUNTS_URL", ""),
        help=f"the Owner pages, for the Sign in links (default: {ACCOUNTS_URL})",
    )
    parser.add_argument(
        "--windows-version",
        default="",
        help="link Windows to this older release while its installer isn't built yet",
    )
    args = parser.parse_args()
    print(
        build(
            downloads_url=args.downloads,
            source=args.source,
            version=args.version,
            accounts=args.accounts,
            windows_version=args.windows_version,
        )
    )
