"""Build the download site into website/_build/ (a folder of static files).

    .venv/bin/python website/build.py [--repo owner/name]

Fills in the version (suite.__version__) and the download links, and
copies the fonts, icons and app icons from the app's own static folder so
the site, like the app, loads nothing from other servers. Publish the
_build folder anywhere that serves files: GitHub Pages (.github/workflows/
site.yml), Netlify, or any web server.
"""

import argparse
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "website"
OUT = SITE / "_build"
DEFAULT_REPO = "Arjit24/Business-suite"
FONTS = ("sora-latin-wght-normal.woff2", "ibm-plex-sans-latin-wght-normal.woff2")


def downloads(repo: str, version: str) -> dict[str, str]:
    """Links to the files the Desktop workflow attaches to the v<version> release."""
    base = f"https://github.com/{repo}/releases/download/v{version}"
    return {
        "windows_url": f"{base}/Business-Suite-Setup-{version}-windows.exe",
        "mac_arm_url": f"{base}/Business-Suite-{version}-macos-arm64.dmg",
        "mac_intel_url": f"{base}/Business-Suite-{version}-macos-intel.dmg",
        "repo_url": f"https://github.com/{repo}",
    }


def build(repo: str = DEFAULT_REPO, out: Path = OUT) -> Path:
    sys.path.insert(0, str(ROOT))
    from suite import __version__

    values = {"version": __version__, **downloads(repo, __version__)}
    html = (SITE / "index.html").read_text(encoding="utf-8")
    css = (SITE / "site.css").read_text(encoding="utf-8")
    for key, value in values.items():
        html = html.replace("{{" + key + "}}", value)
    if "{{" in html:
        raise SystemExit("index.html has a placeholder build.py doesn't fill in")

    if out.exists():
        shutil.rmtree(out)
    (out / "img").mkdir(parents=True)
    (out / "fonts").mkdir()
    (out / "index.html").write_text(html, encoding="utf-8")
    (out / "site.css").write_text(css, encoding="utf-8")
    for picture in (SITE / "img").glob("*.jpg"):
        shutil.copy(picture, out / "img" / picture.name)
    shutil.copy(ROOT / "static/vendor/lucide/sprite.svg", out / "img/icons.svg")
    for size in (32, 180):
        shutil.copy(ROOT / f"static/suite/icon-{size}.png", out / f"img/icon-{size}.png")
    for font in FONTS:
        shutil.copy(ROOT / "static/vendor/fonts" / font, out / "fonts" / font)
    for licence in ("LICENSE-Sora.txt", "LICENSE-IBMPlexSans.txt"):
        shutil.copy(ROOT / "static/vendor/fonts" / licence, out / "fonts" / licence)
    shutil.copy(ROOT / "static/vendor/lucide/LICENSE", out / "img/icons-LICENSE.txt")
    (out / ".nojekyll").write_text("")
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", default=DEFAULT_REPO, help="GitHub owner/name for links")
    print(build(parser.parse_args().repo))
