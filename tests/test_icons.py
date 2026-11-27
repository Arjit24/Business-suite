"""Every icon a template or manifest asks for is in the vendored sprite."""

import re

from core.modules import discover
from suite.settings.base import BASE_DIR

SPRITE = BASE_DIR / "static/vendor/lucide/sprite.svg"
ICON_TAG = re.compile(r"""\{%\s*icon\s+["']([a-z0-9-]+)["']""")


def sprite_icons():
    return set(re.findall(r'<symbol id="([a-z0-9-]+)"', SPRITE.read_text(encoding="utf-8")))


def used_in_templates():
    for folder in ("templates", "core", "contacts", "modules"):
        for path in (BASE_DIR / folder).rglob("*.html"):
            for name in ICON_TAG.findall(path.read_text(encoding="utf-8")):
                yield name, path.relative_to(BASE_DIR)


def test_template_icons_exist():
    available = sprite_icons()
    missing = [(name, str(path)) for name, path in used_in_templates() if name not in available]
    assert not missing


def test_menu_icons_exist():
    available = sprite_icons() | {""}
    for found in discover():
        for menu in getattr(found.manifest, "menus", ()):
            for item in menu.all_items():
                assert item.icon in available, (found.manifest.key, item.label, item.icon)


def test_icon_tag_renders_a_sprite_reference():
    from django.template import Context, Template

    html = Template('{% load suite_ui %}{% icon "package" "icon-lg" %}').render(Context())
    assert 'class="icon icon-lg"' in html
    assert "/static/vendor/lucide/sprite.svg#package" in html
