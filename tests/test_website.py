"""The download site builds, fills in every placeholder and loads nothing
from other servers (links to GitHub for the downloads are fine)."""

import importlib.util
import re

from suite import __version__
from suite.settings.base import BASE_DIR


def build(tmp_path):
    spec = importlib.util.spec_from_file_location("website_build", BASE_DIR / "website/build.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.build("someone/suite", out=tmp_path / "out")


def test_site_builds_with_links_and_assets(tmp_path):
    out = build(tmp_path)
    html = (out / "index.html").read_text(encoding="utf-8")
    assert "{{" not in html
    assert (
        f"releases/download/v{__version__}/Business-Suite-Setup-{__version__}-windows.exe" in html
    )
    assert f"Business-Suite-{__version__}-macos-arm64.dmg" in html
    assert "github.com/someone/suite" in html
    for name in ("img/icons.svg", "img/dashboard.jpg", "fonts/sora-latin-wght-normal.woff2"):
        assert (out / name).exists(), name


def test_site_loads_nothing_remote(tmp_path):
    out = build(tmp_path)
    html = (out / "index.html").read_text(encoding="utf-8")
    css = (out / "site.css").read_text(encoding="utf-8")
    assert not re.search(r"""<(?:script|img|link)[^>]+(?:src|href)=["']https?://""", html)
    assert not re.search(r"""url\(\s*["']?https?://""", css)


def test_site_icons_exist(tmp_path):
    out = build(tmp_path)
    html = (out / "index.html").read_text(encoding="utf-8")
    sprite = (out / "img/icons.svg").read_text(encoding="utf-8")
    for name in set(re.findall(r'icons\.svg#([a-z0-9-]+)"', html)):
        assert f'id="{name}"' in sprite, name
