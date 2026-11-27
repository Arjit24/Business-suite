from django.conf import settings
from django.core.checks import Error, Tags, register

from core.public_urls import public_url_names

LOGIN_MIDDLEWARE = "django.contrib.auth.middleware.LoginRequiredMiddleware"


@register(Tags.security, Tags.urls)
def check_login_required(app_configs=None, **kwargs):
    errors = []
    if LOGIN_MIDDLEWARE not in settings.MIDDLEWARE:
        errors.append(
            Error(f"{LOGIN_MIDDLEWARE} must be in MIDDLEWARE.", id="core.E001"),
        )
    allowed = set(getattr(settings, "PUBLIC_URL_NAMES", ()))
    for name in sorted(public_url_names() - allowed):
        errors.append(
            Error(
                f"URL '{name}' is reachable without login but is not in PUBLIC_URL_NAMES.",
                hint="Remove @login_not_required, or add the URL name to PUBLIC_URL_NAMES.",
                id="core.E002",
            )
        )
    return errors


@register()
def check_module_manifests(app_configs=None, **kwargs):
    from core.modules import discover, manifest_errors

    return [Error(message, id=code) for code, message in manifest_errors(discover())]
