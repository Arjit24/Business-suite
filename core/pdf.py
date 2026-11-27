"""Fonts and text for the PDFs the suite makes (ReportLab).

The PDF standard fonts only cover Western European text, so the suite embeds
Noto Sans (Latin, Greek, Cyrillic, ₹ and other currency signs) plus Noto Sans
for the main Indian scripts (core/fonts, SIL Open Font License). `text()`
wraps each run of a script in its font, so a line can mix English and Hindi,
and HarfBuzz (uharfbuzz) shapes the scripts that need it (conjuncts, vowel
signs). Without uharfbuzz the PDF still renders, unshaped.

    from core import pdf
    styles = pdf.styles()
    Paragraph(pdf.text(contact.name), styles["body"])
"""

import functools
import unicodedata
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

FONT_DIR = Path(__file__).resolve().parent / "fonts"
BASE = "Suite"
BOLD = "Suite-Bold"

# Unicode ranges of the scripts with their own font, and that font's file stem.
SCRIPTS = (
    ("Devanagari", ((0x0900, 0x097F), (0xA8E0, 0xA8FF), (0x1CD0, 0x1CFF))),
    ("Bengali", ((0x0980, 0x09FF),)),
    ("Gurmukhi", ((0x0A00, 0x0A7F),)),
    ("Gujarati", ((0x0A80, 0x0AFF),)),
    ("Tamil", ((0x0B80, 0x0BFF),)),
    ("Telugu", ((0x0C00, 0x0C7F),)),
    ("Kannada", ((0x0C80, 0x0CFF),)),
    ("Malayalam", ((0x0D00, 0x0D7F),)),
)
# Joiners and the danda belong to the script around them. Everything else that
# isn't in one of the scripts above (spaces, digits, punctuation) uses Noto
# Sans, which has them all.
JOINERS = {"\u200c", "\u200d", "\u0964", "\u0965"}


@functools.cache
def register_fonts() -> None:
    """Register the embedded fonts with ReportLab (once per process)."""
    from reportlab.lib.fonts import addMapping
    from reportlab.pdfbase.pdfmetrics import registerFontFamily

    def add(name, stem, weight):
        pdfmetrics.registerFont(TTFont(name, str(FONT_DIR / f"{stem}_{weight}.ttf")))

    add(BASE, "NotoSans", "400Regular")
    add(BOLD, "NotoSans", "700Bold")
    registerFontFamily(BASE, normal=BASE, bold=BOLD, italic=BASE, boldItalic=BOLD)
    for script, _ranges in SCRIPTS:
        name = f"{BASE}-{script}"
        add(name, f"NotoSans{script}", "400Regular")
        add(f"{name}-Bold", f"NotoSans{script}", "700Bold")
        registerFontFamily(
            name, normal=name, bold=f"{name}-Bold", italic=name, boldItalic=f"{name}-Bold"
        )
        addMapping(name, 1, 0, f"{name}-Bold")


def script_of(char: str) -> str:
    """The script name for a character with its own font, or "" for Latin and others."""
    code = ord(char)
    for script, ranges in SCRIPTS:
        if any(low <= code <= high for low, high in ranges):
            return script
    return ""


def text(value) -> str:
    """Escape `value` for ReportLab's paragraph markup, keep line breaks, and put
    each run of an Indian script in its own font."""
    register_fonts()
    chars = list(str(value or ""))
    scripts = _scripts(chars)
    runs, current, script = [], [], ""
    for char, found in zip(chars, scripts, strict=True):
        if found != script and current:
            runs.append((script, "".join(current)))
            current = []
        script = found
        current.append(char)
    if current:
        runs.append((script, "".join(current)))
    parts = []
    for script, chunk in runs:
        chunk = _covered(chunk, f"{BASE}-{script}" if script else BASE)
        chunk = escape(chunk).replace("\n", "<br/>")
        parts.append(f'<font name="{BASE}-{script}">{chunk}</font>' if script else chunk)
    return "".join(parts)


def _scripts(chars: list[str]) -> list[str]:
    """The font script for each character. Letters and marks decide; spaces
    use the main font; punctuation and digits take the script of the word they
    touch (the letter before them, else the one after), because ReportLab
    shapes a whole word in one go and garbles a word that mixes two fonts."""
    decided = []
    for char in chars:
        if char in JOINERS:
            decided.append(None)
        elif char.isspace():
            decided.append("")
        elif unicodedata.category(char)[0] in "LM":
            decided.append(script_of(char))
        else:
            decided.append(None)  # punctuation, digits, symbols: decided below
    result = list(decided)
    for i, found in enumerate(decided):
        if found is not None:
            continue
        before = next((decided[j] for j in range(i - 1, -1, -1) if decided[j] is not None), None)
        after = next((decided[j] for j in range(i + 1, len(chars)) if decided[j] is not None), None)
        joined_before = i > 0 and not chars[i - 1].isspace()
        script = before if joined_before and before is not None else after or ""
        if script and not _has_glyph(f"{BASE}-{script}", chars[i]):
            script = ""
        result[i] = script
    return result


def _has_glyph(font_name: str, char: str) -> bool:
    return ord(char) in pdfmetrics.getFont(font_name).face.charToGlyph


def _covered(chunk: str, font_name: str) -> str:
    """Replace characters the font doesn't have with "?": ReportLab's shaper
    fails on a missing glyph. Line breaks and tabs are kept."""
    glyphs = pdfmetrics.getFont(font_name).face.charToGlyph
    return "".join(c if c in "\n\t" or ord(c) in glyphs else "?" for c in chunk)


def styles(shaping: bool = True) -> dict:
    """Paragraph styles in the embedded fonts, with shaping on (see `build`)."""
    register_fonts()
    sample = getSampleStyleSheet()
    body = ParagraphStyle(
        "body", parent=sample["BodyText"], fontName=BASE, shaping=1 if shaping else 0
    )
    return {
        "body": body,
        "small": ParagraphStyle("small", parent=body, fontSize=8.5, leading=11),
        "title": ParagraphStyle(
            "title", parent=sample["Title"], fontName=BOLD, fontSize=20, shaping=body.shaping
        ),
    }


def build(make) -> bytes:
    """Run `make(styles)`, which returns the PDF bytes, with shaping on. If
    ReportLab's shaper fails on some text (it does on a word that mixes two
    Indian scripts), build it again unshaped, so there's always a PDF."""
    try:
        return make(styles(shaping=True))
    except (AttributeError, KeyError, ValueError):
        return make(styles(shaping=False))
