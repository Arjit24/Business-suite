"""Cloudflare Turnstile check for creating a business (spam protection, no personal data).

Only the secret and the visitor's token are sent to Cloudflare; the visitor's address
(``remoteip``) is deliberately left out.
"""

import json
import urllib.parse
import urllib.request

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


class TurnstileFailed(Exception):
    pass


def _post(url: str, data: bytes) -> bytes:
    request = urllib.request.Request(  # noqa: S310 - https URL from settings
        url, data=data, headers={"Content-Type": "application/x-www-form-urlencoded"}
    )
    with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310
        return response.read()


def check(token) -> None:
    if not settings.ACCOUNTS_TURNSTILE_REQUIRED:
        return
    secret = settings.ACCOUNTS_TURNSTILE_SECRET
    if not secret:
        raise ImproperlyConfigured("Set ACCOUNTS_TURNSTILE_SECRET (or switch Turnstile off).")
    if not isinstance(token, str) or not token or len(token) > 2048:
        raise TurnstileFailed("Missing check token.")
    data = urllib.parse.urlencode({"secret": secret, "response": token}).encode()
    try:
        answer = json.loads(_post(settings.ACCOUNTS_TURNSTILE_URL, data))
    except (OSError, ValueError) as error:
        raise TurnstileFailed("Couldn't check the token.") from error
    if not isinstance(answer, dict) or answer.get("success") is not True:
        raise TurnstileFailed("The check failed.")
