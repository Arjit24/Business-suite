"""The download site builds, fills in every placeholder and loads nothing
from other servers (links to where the installers are hosted are fine)."""

import importlib.util
import json
import re

import pytest

from suite import __version__
from suite.settings.base import BASE_DIR


def build(tmp_path, **options):
    spec = importlib.util.spec_from_file_location("website_build", BASE_DIR / "website/build.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.build(out=tmp_path / "out", **options)


def pages(out):
    return {name: (out / name).read_text(encoding="utf-8") for name in ("index.html", "help.html")}


def test_site_builds_with_links_and_assets(tmp_path):
    out = build(tmp_path)
    for name, html in pages(out).items():
        assert "{{" not in html, name
        assert f"releases/download/v{__version__}/Orvel-Setup-{__version__}-windows.exe" in html
        assert f"Orvel-{__version__}-macos-arm64.dmg" in html
        assert "Source code" not in html  # no link into a private repository
    for name in (
        "img/icons.svg",
        "img/mark-live.svg",
        "img/icon.svg",
        "img/dashboard.jpg",
        "fonts/young-serif-latin-400-normal.woff2",
        "fonts/spline-sans-latin-wght-normal.woff2",
        "fonts/LICENSE-YoungSerif.txt",
    ):
        assert (out / name).exists(), name


def test_downloads_from_our_own_host_and_source_link(tmp_path):
    out = build(
        tmp_path, downloads_url="https://downloads.example.com/", source="https://github.com/a/b"
    )
    for html in pages(out).values():
        assert (
            f'href="https://downloads.example.com/v{__version__}/Orvel-{__version__}-macos-intel.dmg"'
            in html
        )
        assert "github.com/a/b/releases" in html and "releases/download" not in html


def test_help_explains_the_ways_back_in(tmp_path):
    help_page = pages(build(tmp_path))["help.html"]
    for words in ("Forgot your password?", "recovery key", "temporary password", "backup codes"):
        assert words in help_page, words


def test_site_loads_nothing_remote(tmp_path):
    out = build(tmp_path)
    css = (out / "site.css").read_text(encoding="utf-8")
    for html in pages(out).values():
        assert not re.search(r"""<(?:script|img|link)[^>]+(?:src|href)=["']https?://""", html)
    assert not re.search(r"""url\(\s*["']?https?://""", css)


def test_site_icons_exist(tmp_path):
    out = build(tmp_path)
    sprite = (out / "img/icons.svg").read_text(encoding="utf-8")
    for html in pages(out).values():
        for name in set(re.findall(r'icons\.svg#([a-z0-9-]+)"', html)):
            assert f'id="{name}"' in sprite, name


def test_site_fonts_exist(tmp_path):
    out = build(tmp_path)
    css = (out / "site.css").read_text(encoding="utf-8")
    fonts = set(re.findall(r'url\("(fonts/[^"]+)"\)', css))
    assert fonts, "site.css names no fonts"
    for name in fonts:
        assert (out / name).exists(), name
    for html in pages(out).values():
        for name in re.findall(r'<link rel="preload" href="(fonts/[^"]+)"', html):
            assert name in fonts, name


def test_windows_can_stay_on_an_older_release(tmp_path):
    out = build(tmp_path, downloads_url="https://downloads.example.com", windows_version="0.3.0")
    index = pages(out)["index.html"]
    assert 'href="https://downloads.example.com/v0.3.0/Orvel-Setup-0.3.0-windows.exe"' in index
    assert json.loads((out / "version.json").read_text(encoding="utf-8"))["windows"] == "0.3.0"
    assert f"/v{__version__}/Orvel-{__version__}-macos-arm64.dmg" in index


@pytest.mark.parametrize("version", ["", "1.2.3"])
def test_version_file_for_the_desktop_app(tmp_path, version):
    out = build(tmp_path, version=version)
    latest = json.loads((out / "version.json").read_text(encoding="utf-8"))
    assert latest == {
        "version": version or __version__,
        "url": "https://orvel.ariv24.com/#download",
    }
    assert 'id="download"' in pages(out)["index.html"]
