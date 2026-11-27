"""Draw the app icons: a rounded tile with four squares (the modules).

    .venv/bin/python desktop/make_icons.py

Writes desktop/icons/business-suite.icns (macOS, needs the system's
iconutil), desktop/icons/business-suite.ico (Windows) and
static/suite/icon-{32,180,512}.png (browser tab and home-screen icons).
"""

import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
TILE = (0x1F, 0x6F, 0x8B, 255)  # deep teal
SQUARE = (255, 255, 255, 255)
ACCENT = (0xF2, 0xB1, 0x34, 255)  # one module "on"


def draw(size: int, margin_ratio: float = 0.0) -> Image.Image:
    scale = 4  # draw large, then shrink, for smooth edges
    big = size * scale
    image = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    pen = ImageDraw.Draw(image)
    margin = big * margin_ratio
    tile = big - 2 * margin
    unit = tile / 24
    pen.rounded_rectangle(
        [margin, margin, margin + tile, margin + tile], radius=5.5 * unit, fill=TILE
    )
    for row in range(2):
        for col in range(2):
            x = margin + (5 + col * 7.5) * unit
            y = margin + (5 + row * 7.5) * unit
            colour = ACCENT if (row, col) == (0, 1) else SQUARE
            pen.rounded_rectangle(
                [x, y, x + 6.5 * unit, y + 6.5 * unit], radius=1.5 * unit, fill=colour
            )
    return image.resize((size, size), Image.LANCZOS)


def main() -> None:
    icons = ROOT / "desktop" / "icons"
    icons.mkdir(exist_ok=True)
    static = ROOT / "static" / "suite"
    for size in (32, 180, 512):
        draw(size).save(static / f"icon-{size}.png", optimize=True)
    sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    draw(256).save(icons / "business-suite.ico", sizes=sizes)
    if shutil.which("iconutil"):
        with tempfile.TemporaryDirectory() as work:
            iconset = Path(work) / "business-suite.iconset"
            iconset.mkdir()
            for base in (16, 32, 128, 256, 512):
                for factor, suffix in ((1, ""), (2, "@2x")):
                    # macOS app icons sit on a transparent margin of about 10%.
                    draw(base * factor, margin_ratio=0.1).save(
                        iconset / f"icon_{base}x{base}{suffix}.png"
                    )
            subprocess.run(  # noqa: S603
                ["iconutil", "-c", "icns", str(iconset), "-o", str(icons / "business-suite.icns")],  # noqa: S607
                check=True,
            )
    else:
        print("iconutil not found (not macOS): business-suite.icns not rebuilt")
    print("icons written")


if __name__ == "__main__":
    main()
