"""GSTIN: the 15-character GST registration number, with its check character."""

import re

from django.core.exceptions import ValidationError

from plugins.india_gst.states import STATES

PATTERN = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def check_character(first14: str) -> str:
    total = 0
    for position, char in enumerate(first14):
        product = CHARS.index(char) * (2 if position % 2 else 1)
        total += product // 36 + product % 36
    return CHARS[(36 - total % 36) % 36]


def normalise(value: str) -> str:
    return re.sub(r"\s+", "", value or "").upper()


def validate(value: str) -> None:
    value = normalise(value)
    if not value:
        return
    if not PATTERN.match(value):
        raise ValidationError("A GSTIN has 15 characters, like 27ABCDE1234F1Z5.")
    if value[:2] not in STATES:
        raise ValidationError(f"{value[:2]} isn't a GST state code.")
    if check_character(value[:14]) != value[14]:
        raise ValidationError("This GSTIN's last character doesn't match. Check for a typo.")


def state_of(value: str) -> str:
    value = normalise(value)
    return value[:2] if value[:2] in STATES else ""
