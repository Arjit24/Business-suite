"""Build the download site into website/_build/ (a folder of static files).

    .venv/bin/python website/build.py [--downloads URL] [--source URL] [--accounts URL]

Fills in the version (suite.__version__) and the download links, and
copies the fonts, icons and app icons from the app's own static folder so
the site, like the app, loads nothing from other servers. Publish the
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
FONTS = ("sora-latin-wght-normal.woff2", "ibm-plex-sans-latin-wght-normal.woff2")


def downloads(version: str, base: str = "", repo: str = DEFAULT_REPO) -> dict[str, str]:
    """Links to the installers the Desktop workflow makes for v<version>:
    under `base` when the files are hosted there, else on the GitHub release."""
    if base:
        folder = f"{base.rstrip('/')}/v{version}"
    else:
        folder = f"https://github.com/{repo}/releases/download/v{version}"
    return {
        "windows_url": f"{folder}/Orvel-Setup-{version}-windows.exe",
        "mac_arm_url": f"{folder}/Orvel-{version}-macos-arm64.dmg",
        "mac_intel_url": f"{folder}/Orvel-{version}-macos-intel.dmg",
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
    out: Path = OUT,
) -> Path:
    sys.path.insert(0, str(ROOT))
    from suite import __version__

    version = version or __version__
    values = {
        "version": version,
        **downloads(version, downloads_url),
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
    (out / "fonts").mkdir()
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
    for font in FONTS:
        shutil.copy(ROOT / "static/vendor/fonts" / font, out / "fonts" / font)
    for licence in ("LICENSE-Sora.txt", "LICENSE-IBMPlexSans.txt"):
        shutil.copy(ROOT / "static/vendor/fonts" / licence, out / "fonts" / licence)
    shutil.copy(ROOT / "static/vendor/lucide/LICENSE", out / "img/icons-LICENSE.txt")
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
    args = parser.parse_args()
    print(
        build(
            downloads_url=args.downloads,
            source=args.source,
            version=args.version,
            accounts=args.accounts,
        )
    )
