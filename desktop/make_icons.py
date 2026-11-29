"""Draw Orvel's mark, the joined ring: four coloured arcs (the modules) that
make one O, on a dark tile that turns grey in dark mode.

    .venv/bin/python desktop/make_icons.py

Writes desktop/icons/business-suite.icns (macOS, needs the system's
iconutil), desktop/icons/business-suite.ico (Windows),
static/suite/icon-{32,180,512}.png (browser tab and home-screen icons) and
three SVGs in static/suite/:

- icon.svg: still; the browser-tab icon.
- mark.svg: the arcs gather into the ring once (the sidebar).
- mark-live.svg: gathers, then turns a quarter at a time (sign-in page,
  website, start-up screen).

The SVGs use the grey tile when the system is in dark mode and keep still
when it asks for reduced motion. App icons themselves can't move.
"""

import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
TILE = "#12141C"  # the sidebar's night colour
TILE_DARK = "#3A3E4B"  # dark mode: grey, so the tile doesn't vanish
EDGE = "rgba(255,255,255,0.10)"  # a hairline so the tile shows on dark backgrounds
ARCS = ("#4F6BF0", "#14B8A6", "#8B6CFA", "#F2B134")  # blue, teal, violet, amber
# On a 100-unit tile: a ring of radius 25, 12 wide, cut into four arcs of 72°
# with 18° gaps; the first (blue) starts 9° past twelve o'clock.
RADIUS, WIDTH, ARC, START = 25, 12, 72, -81


def _rgb(hex_colour: str) -> tuple[int, int, int, int]:
    value = hex_colour.lstrip("#")
    return (int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16), 255)


def draw(size: int, margin_ratio: float = 0.0, tile: str = TILE) -> Image.Image:
    scale = 4  # draw large, then shrink, for smooth edges
    big = size * scale
    image = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    pen = ImageDraw.Draw(image)
    margin = big * margin_ratio
    unit = (big - 2 * margin) / 100
    pen.rounded_rectangle(
        [margin, margin, big - margin, big - margin], radius=23 * unit, fill=_rgb(tile)
    )
    centre, outer = big / 2, (RADIUS + WIDTH / 2) * unit
    box = [centre - outer, centre - outer, centre + outer, centre + outer]
    for i, colour in enumerate(ARCS):
        start = START + i * 90
        pen.arc(box, start, start + ARC, fill=_rgb(colour), width=round(WIDTH * unit))
    return image.resize((size, size), Image.LANCZOS)


# --- SVG ------------------------------------------------------------------------------------

STILL_CSS = f"""
.tile {{ fill: {TILE}; }}
@media (prefers-color-scheme: dark) {{ .tile {{ fill: {TILE_DARK}; }} }}"""

GATHER_CSS = """
.a { transform-origin: 50px 50px; animation: gather .9s cubic-bezier(.2,.8,.2,1) both; }
.a:nth-child(2) { animation-delay: .08s; }
.a:nth-child(3) { animation-delay: .16s; }
.a:nth-child(4) { animation-delay: .24s; }
@keyframes gather { from { transform: rotate(-120deg) scale(.4); opacity: 0; } }"""

TURN_CSS = """
.turn { transform-origin: 50px 50px; animation: turn 6s cubic-bezier(.7,0,.3,1) 1.2s infinite; }
@keyframes turn {
  0%, 18% { transform: rotate(0); } 25%, 43% { transform: rotate(90deg); }
  50%, 68% { transform: rotate(180deg); } 75%, 93% { transform: rotate(270deg); }
  100% { transform: rotate(360deg); } }"""

STILL_MOTION = """
@media (prefers-reduced-motion: reduce) { .a, .turn { animation: none; } }"""


def svg(css: str) -> str:
    arcs = "".join(
        f'<circle class="a" cx="50" cy="50" r="{RADIUS}" fill="none" stroke="{colour}" '
        f'stroke-width="{WIDTH}" pathLength="100" stroke-dasharray="20 80" '
        f'stroke-dashoffset="{-(i * 25 + 2.5)}"/>'
        for i, colour in enumerate(ARCS)
    )
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
        f"<style>{css}\n</style>"
        f'<rect class="tile" width="100" height="100" rx="23"/>'
        f'<rect x=".5" y=".5" width="99" height="99" rx="22.5" fill="none" stroke="{EDGE}"/>'
        f'<g class="turn"><g transform="rotate(-90 50 50)">{arcs}</g></g>'
        "</svg>\n"
    )


def main() -> None:
    icons = ROOT / "desktop" / "icons"
    icons.mkdir(exist_ok=True)
    static = ROOT / "static" / "suite"
    (static / "icon.svg").write_text(svg(STILL_CSS), encoding="utf-8")
    (static / "mark.svg").write_text(svg(STILL_CSS + GATHER_CSS + STILL_MOTION), encoding="utf-8")
    (static / "mark-live.svg").write_text(
        svg(STILL_CSS + GATHER_CSS + TURN_CSS + STILL_MOTION), encoding="utf-8"
    )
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
