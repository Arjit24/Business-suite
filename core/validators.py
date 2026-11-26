"""Validators for generic, international values (no country-specific rules)."""

import re
from functools import cache
from zoneinfo import available_timezones

from django.core.exceptions import ValidationError

_CURRENCY = re.compile(r"[A-Z]{3}")
_COUNTRY = re.compile(r"[A-Z]{2}")
# BCP 47 language tag, the common subset: language, optional script, optional region.
# e.g. "en", "en-GB", "pt-BR", "zh-Hant-TW", "es-419".
_LOCALE = re.compile(r"[a-z]{2,3}(-[A-Z][a-z]{3})?(-([A-Z]{2}|\d{3}))?")


@cache
def timezone_names() -> list[str]:
    """IANA timezone names, sorted ("Africa/Abidjan" … "UTC")."""
    return sorted(available_timezones())


def validate_currency_code(value: str) -> None:
    if not _CURRENCY.fullmatch(value or ""):
        raise ValidationError(
            "Enter a three-letter ISO 4217 currency code in capitals, like EUR or JPY.",
            code="invalid_currency",
        )


def validate_country_code(value: str) -> None:
    if not _COUNTRY.fullmatch(value or ""):
        raise ValidationError(
            "Enter a two-letter ISO 3166 country code in capitals, like DE or BR.",
            code="invalid_country",
        )


def validate_timezone(value: str) -> None:
    if value not in timezone_names():
        raise ValidationError(
            "Choose a timezone from the list, like Europe/Paris or UTC.",
            code="invalid_timezone",
        )


def validate_locale(value: str) -> None:
    if not _LOCALE.fullmatch(value or ""):
        raise ValidationError(
            "Enter a language tag like en, en-GB or pt-BR.",
            code="invalid_locale",
        )
