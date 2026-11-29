"""The mark: generated files are in step with make_icons.py, and the
start-up screen shows it."""

import xml.etree.ElementTree as ET

from desktop import launcher, make_icons
from suite.settings.base import BASE_DIR

STATIC = BASE_DIR / "static" / "suite"


def test_svgs_match_the_generator():
    still = make_icons.svg(make_icons.STILL_CSS)
    assert (STATIC / "icon.svg").read_text(encoding="utf-8") == still
    for name in ("icon.svg", "mark.svg", "mark-live.svg"):
        text = (STATIC / name).read_text(encoding="utf-8")
        ET.fromstring(text)  # noqa: S314 (our own file) - well-formed, so browsers draw it
        assert "prefers-color-scheme: dark" in text, name
        assert text.count('class="a"') == 4, name
    for name in ("mark.svg", "mark-live.svg"):
        assert "prefers-reduced-motion" in (STATIC / name).read_text(encoding="utf-8"), name
    assert "@keyframes turn" in (STATIC / "mark-live.svg").read_text(encoding="utf-8")


def test_start_up_screen_shows_the_mark():
    splash = launcher.splash_page()
    assert "<svg" in splash and "@keyframes turn" in splash
    assert "Starting Orvel" in splash
