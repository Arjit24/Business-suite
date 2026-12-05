"""``manage.py check`` (and runserver, migrate) fail until the secrets are set."""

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
