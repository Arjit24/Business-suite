"""Build static/vendor/lucide/sprite.svg from an unpacked lucide-static package.

    npm pack lucide-static@<version>      (in an empty temporary folder)
    tar -xzf lucide-static-<version>.tgz
    .venv/bin/python static/vendor/make_icon_sprite.py <folder>/package

Only the icons named in ICONS go into the sprite. Templates use them with
`{% load suite_ui %}{% icon "package" %}`; tests/test_icons.py checks that
every icon a template asks for is in the sprite.
"""

import re
import shutil
import sys
from pathlib import Path

ICON_WORDS = """
arrow-left arrow-left-right arrow-right archive badge-check ban banknote boxes
building-2 calendar calendar-check chart-column check chevron-down chevron-right
circle-alert circle-check circle-dollar-sign clock contact database download
external-link eye file-spreadsheet file-text filter folder-kanban handshake
hard-drive hash history info kanban layers layout-dashboard list lock log-out
mail map-pin menu monitor package package-check package-plus pencil percent
phone plus printer receipt refresh-cw rotate-ccw scroll-text search send
server settings shield-check shopping-cart sliders-horizontal sticky-note
trash-2 trending-up triangle-alert truck upload user user-plus users wallet
warehouse wifi-off x
"""
ICONS = ICON_WORDS.split()

HERE = Path(__file__).resolve().parent


def main(package: Path) -> None:
    symbols = []
    for name in sorted(ICONS):
        svg = (package / "icons" / f"{name}.svg").read_text(encoding="utf-8")
        body = re.search(r"<svg[^>]*>(.*)</svg>", svg, re.S).group(1)
        body = " ".join(line.strip() for line in body.strip().splitlines())
        symbols.append(f'<symbol id="{name}" viewBox="0 0 24 24">{body}</symbol>')
    out = HERE / "lucide"
    out.mkdir(exist_ok=True)
    version = re.search(r"lucide-static v([\d.]+)", svg).group(1)
    (out / "sprite.svg").write_text(
        f"<!-- lucide-static v{version}, ISC licence (LICENSE); {len(symbols)} icons -->\n"
        '<svg xmlns="http://www.w3.org/2000/svg">\n' + "\n".join(symbols) + "\n</svg>\n",
        encoding="utf-8",
    )
    shutil.copy(package / "LICENSE", out / "LICENSE")
    print(f"{len(symbols)} icons from lucide-static {version}")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
