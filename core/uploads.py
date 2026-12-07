"""Checks for files people upload (receipts, staff documents).

A file is accepted for what it is, not what its name says: a PDF starts
with %PDF, a photo opens as one (or is an iPhone HEIC photo).
"""

from django.core.exceptions import ValidationError

MAX_BYTES = 10 * 1024 * 1024
TYPES = ["pdf", "jpg", "jpeg", "png", "webp", "heic"]
HEIC_BRANDS = (b"ftypheic", b"ftypheix", b"ftypmif1", b"ftypmsf1")


def check_photo_or_pdf(upload, *, what: str = "The file", max_bytes: int = MAX_BYTES) -> None:
    """Raise ValidationError unless `upload` is a photo or a PDF of at most max_bytes."""
    if not upload:
        return
    if upload.size > max_bytes:
        raise ValidationError(f"{what} must be {max_bytes // (1024 * 1024)} MB or smaller.")
    head = upload.read(16)
    upload.seek(0)
    if head.startswith(b"%PDF"):
        return
    if head[4:12] in HEIC_BRANDS:
        return  # a photo from an iPhone
    from PIL import Image, UnidentifiedImageError

    try:
        with Image.open(upload) as image:
            image.verify()
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as error:
        raise ValidationError(f"{what} must be a photo or a PDF.") from error
    finally:
        upload.seek(0)


IMAGE_FORMATS = ("PNG", "JPEG", "WEBP")
# A logo or picture this many pixels or more is refused before it is decoded
# (a small file can claim a huge picture: a "decompression bomb").
MAX_PIXELS = 40_000_000


def check_image(upload, *, what: str = "The picture", max_bytes: int = MAX_BYTES) -> None:
    """Raise ValidationError unless `upload` is a PNG, JPEG or WebP picture of
    at most max_bytes. SVG is refused: it can carry scripts and links, and
    PDFs can't draw it."""
    if not upload:
        return
    if upload.size > max_bytes:
        raise ValidationError(f"{what} must be {max_bytes // (1024 * 1024)} MB or smaller.")
    head = upload.read(512)
    upload.seek(0)
    if b"<svg" in head.lower() or head.lstrip().startswith(b"<?xml"):
        raise ValidationError(f"{what} can't be an SVG. Save it as a PNG and upload that.")
    from PIL import Image, UnidentifiedImageError

    unreadable = (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError)
    try:
        with Image.open(upload) as image:
            if image.format not in IMAGE_FORMATS:
                raise ValidationError(f"{what} must be a PNG, JPEG or WebP picture.")
            if image.width * image.height >= MAX_PIXELS:
                raise ValidationError(f"{what} is too large; make it smaller than 6000 × 6000.")
            image.verify()
    except (*unreadable, ValueError) as error:
        raise ValidationError(f"{what} must be a PNG, JPEG or WebP picture.") from error
    finally:
        upload.seek(0)
