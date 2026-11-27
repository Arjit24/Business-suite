import io

import pytest

from core import pdf


def test_text_wraps_indian_scripts_in_their_fonts():
    assert pdf.text("Tea & cake") == "Tea &amp; cake"
    assert pdf.text("चाय, chai") == '<font name="Suite-Devanagari">चाय,</font> chai'
    assert pdf.text("सत्य\u0964 ok") == '<font name="Suite-Devanagari">सत्य\u0964</font> ok'
    assert pdf.text("தேநீர் / ಚಹಾ") == (
        '<font name="Suite-Tamil">தேநீர்</font> / <font name="Suite-Kannada">ಚಹಾ</font>'
    )
    assert pdf.text("tea \U0001f375") == "tea ?"  # no font has the emoji
    # Punctuation goes with the word it touches, so no word mixes two fonts.
    assert pdf.text("(श्री) ok!") == '<font name="Suite-Devanagari">(श्री)</font> ok!'
    assert pdf.text("धन्यवाद! ₹500") == ('<font name="Suite-Devanagari">धन्यवाद!</font> ₹500')
    assert pdf.text("a\nb") == "a<br/>b"
    assert pdf.text(None) == ""


def test_script_of():
    assert pdf.script_of("क") == "Devanagari" and pdf.script_of("₹") == ""
    assert pdf.script_of("ক") == "Bengali" and pdf.script_of("a") == ""


@pytest.mark.parametrize(
    "sample", ["₹1,250.00 Assam tea", "नमस्ते – दुनिया (2)", "ગુજરાતી", "മലയാളം", "chai \U0001f375"]
)
def test_fonts_render_and_embed(sample):
    from reportlab.platypus import Paragraph, SimpleDocTemplate

    buffer = io.BytesIO()
    styles = pdf.styles()
    SimpleDocTemplate(buffer).build([Paragraph(pdf.text(sample), styles["body"])])
    data = buffer.getvalue()
    assert data.startswith(b"%PDF") and b"FontFile2" in data  # an embedded TrueType font


def test_build_falls_back_to_unshaped_text():
    from reportlab.platypus import Paragraph, SimpleDocTemplate

    def make(styles):
        buffer = io.BytesIO()
        mixed = pdf.text("चेன்னை")  # two scripts inside one word: the shaper fails
        SimpleDocTemplate(buffer).build([Paragraph(mixed, styles["body"])])
        return buffer.getvalue()

    assert pdf.build(make).startswith(b"%PDF")


def test_every_font_file_is_there():
    for script, _ranges in pdf.SCRIPTS:
        for weight in ("400Regular", "700Bold"):
            assert (pdf.FONT_DIR / f"NotoSans{script}_{weight}.ttf").exists()
