"""Business and member numbers.

A number is 20 characters of Crockford base32: a kind letter (``B`` for a business, ``M`` for
a member) and 19 random characters (95 random bits), shown as ``B7QK-4M2X-9TRD-E61H-PZ0W``.
Typing is forgiving: case, dashes and spaces don't matter, and the look-alike letters I and L
read as 1, O as 0.

Numbers are never stored. The database keeps ``HMAC-SHA256(pepper, number)``: numbers are long
random secrets, so a fast keyed hash is enough and still allows lookup, and the pepper lives in
the server's environment, so a stolen database alone is useless.
"""

import hashlib
import hmac
import secrets

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # Crockford base32
LENGTH = 20
BUSINESS = "B"
MEMBER = "M"
_LOOK_ALIKES = str.maketrans({"I": "1", "L": "1", "O": "0"})
MIN_PEPPER_LENGTH = 32


class BadNumber(ValueError):
    """Not a well-formed number of the expected kind."""


def new_number(kind: str) -> str:
    """A fresh random number of ``kind`` (``BUSINESS`` or ``MEMBER``), without dashes."""
    if kind not in (BUSINESS, MEMBER):
        raise ValueError(f"Unknown kind of number: {kind!r}")
    return kind + "".join(secrets.choice(ALPHABET) for _ in range(LENGTH - 1))


def normalise(text: str, kind: str) -> str:
    """The canonical form of a typed number, or ``BadNumber``."""
    if not isinstance(text, str):
        raise BadNumber("A number must be text.")
    cleaned = "".join(text.split()).replace("-", "").upper().translate(_LOOK_ALIKES)
    if len(cleaned) != LENGTH or any(c not in ALPHABET for c in cleaned):
        raise BadNumber("That isn't a valid number.")
    if cleaned[0] != kind:
        raise BadNumber("That isn't a valid number.")
    return cleaned


def display(number: str) -> str:
    """``B7QK4M2X…`` → ``B7QK-4M2X-…``, groups of four."""
    return "-".join(number[i : i + 4] for i in range(0, len(number), 4))


BUSINESS_ID_LENGTH = 10


def new_business_id() -> str:
    """A fresh business ID: 10 random digits (not a secret; the website password is)."""
    return "".join(secrets.choice("0123456789") for _ in range(BUSINESS_ID_LENGTH))


def normalise_business_id(text: str) -> str:
    """The 10 digits of a typed business ID (dashes and spaces ignored), or ``BadNumber``."""
    if not isinstance(text, str):
        raise BadNumber("A business ID must be text.")
    cleaned = "".join(text.split()).replace("-", "")
    if len(cleaned) != BUSINESS_ID_LENGTH or not cleaned.isascii() or not cleaned.isdigit():
        raise BadNumber("That isn't a business ID.")
    return cleaned


def display_business_id(business_id: str) -> str:
    """``4821093756`` → ``48210-93756``."""
    return f"{business_id[:5]}-{business_id[5:]}"


def pepper() -> bytes:
    value = settings.ACCOUNTS_PEPPER
    if not value or len(value) < MIN_PEPPER_LENGTH:
        raise ImproperlyConfigured(
            f"ACCOUNTS_PEPPER must be set to at least {MIN_PEPPER_LENGTH} random characters."
        )
    return value.encode()


def number_hash(number: str) -> str:
    """Hex HMAC-SHA256 of a normalised number, as stored in the database."""
    return hmac.new(pepper(), number.encode(), hashlib.sha256).hexdigest()
