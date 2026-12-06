"""``manage.py check`` (and runserver, migrate) fail until the secrets are set."""

from django.conf import settings
from django.core.checks import Error, register
from django.core.exceptions import ImproperlyConfigured

from . import numbers, signing


@register()
def secrets_are_set(app_configs, **kwargs):
    errors = []
    try:
        numbers.pepper()
    except ImproperlyConfigured as error:
        errors.append(Error(str(error), id="accounts.E001"))
    try:
        signing.key_ring()
    except ImproperlyConfigured as error:
        errors.append(Error(str(error), id="accounts.E002"))
    return errors


@register()
def turnstile_is_set(app_configs, **kwargs):
    """Creating accounts (/new and POST /v1/businesses) needs both Turnstile keys."""
    if not settings.ACCOUNTS_TURNSTILE_REQUIRED:
        return []
    missing = [
        name
        for name in ("ACCOUNTS_TURNSTILE_SECRET", "ACCOUNTS_TURNSTILE_SITE_KEY")
        if not getattr(settings, name, "")
    ]
    return [
        Error(f"Set {name} (or ACCOUNTS_TURNSTILE_REQUIRED=0).", id="accounts.E003")
        for name in missing
    ]
