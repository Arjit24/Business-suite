"""Two-step sign-in with an authenticator app (TOTP, RFC 6238).

After the password, people who have it on type the 6-digit code from their
app (Google Authenticator, Microsoft Authenticator, 1Password, …) or a
one-time backup code. A code can't be used twice, and wrong codes count
towards the sign-in lockout (django-axes), like wrong passwords.

The pending sign-in lives in the session between the two steps and expires
after five minutes. Owners can require two-step sign-in for everyone
(BusinessProfile.require_two_factor): RequireTwoFactorMiddleware then sends
anyone without it to set it up before they can do anything else.
"""

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote

from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.signals import user_login_failed
from django.db import transaction
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone

from core.models import BackupCode, BusinessProfile, TwoFactor

STEP = 30  # seconds per code
DIGITS = 6
DRIFT = 1  # accept the code before and after, for phone clocks that are a little off
PENDING_SECONDS = 300
BACKUP_CODES = 10
SESSION_KEY = "two_factor_pending"


# --- codes ------------------------------------------------------------------------


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _key(secret: str) -> bytes:
    return base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)


def code_at(secret: str, step: int) -> str:
    digest = hmac.new(_key(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(number % 10**DIGITS).zfill(DIGITS)


def current_step(now: float | None = None) -> int:
    return int((time.time() if now is None else now) // STEP)


def matching_step(secret: str, code: str, now: float | None = None) -> int | None:
    """The time step the code belongs to (allowing for drift), or None."""
    code = "".join(ch for ch in str(code) if ch.isdigit())
    if len(code) != DIGITS:
        return None
    step = current_step(now)
    for candidate in range(step - DRIFT, step + DRIFT + 1):
        if hmac.compare_digest(code_at(secret, candidate), code):
            return candidate
    return None


def setup_uri(two_factor: TwoFactor, issuer: str) -> str:
    """The otpauth:// link an authenticator app reads from the QR code."""
    label = quote(f"{issuer}:{two_factor.user.get_username()}")
    return (
        f"otpauth://totp/{label}?secret={two_factor.secret}"
        f"&issuer={quote(issuer)}&algorithm=SHA1&digits={DIGITS}&period={STEP}"
    )


def qr_svg(data: str) -> str:
    """The QR code as inline SVG (made here, so it works offline)."""
    import io

    import segno

    out = io.BytesIO()
    segno.make(data, error="m").save(
        out,
        kind="svg",
        scale=5,
        border=2,
        xmldecl=False,
        svgns=True,
        dark="#1A1D29",
        light="#FFFFFF",
    )
    return out.getvalue().decode()


# --- turning it on and off ----------------------------------------------------------


def status(user) -> TwoFactor | None:
    return TwoFactor.objects.filter(user=user).first()


def is_on(user) -> bool:
    return TwoFactor.objects.filter(user=user, confirmed_at__isnull=False).exists()


def start_setup(user) -> TwoFactor:
    """A new secret, not yet confirmed (re-used while setup isn't finished)."""
    found = status(user)
    return found if found else TwoFactor.objects.create(user=user, secret=new_secret())


@transaction.atomic
def confirm_setup(user, code) -> list[str] | None:
    """Switch it on if the code from the app is right. Returns the new backup
    codes (shown once), or None for a wrong code."""
    found = TwoFactor.objects.select_for_update().filter(user=user).first()
    if found is None or found.is_on:
        return None
    step = matching_step(found.secret, code)
    if step is None:
        return None
    found.confirmed_at = timezone.now()
    found.last_step = step
    found.save()
    return new_backup_codes(user)


def new_backup_codes(user) -> list[str]:
    """Replace the person's backup codes; return them once, in plain text."""
    BackupCode.objects.filter(user=user).delete()
    codes = [f"{secrets.randbelow(10**8):08d}" for _ in range(BACKUP_CODES)]
    for code in codes:
        BackupCode.objects.create(user=user, code_hash=make_password(code))
    return [f"{code[:4]}-{code[4:]}" for code in codes]


def backup_codes_left(user) -> int:
    return BackupCode.objects.filter(user=user, used_at__isnull=True).count()


def turn_off(user) -> None:
    TwoFactor.objects.filter(user=user).delete()
    BackupCode.objects.filter(user=user).delete()


# --- checking a code at sign-in -------------------------------------------------------


@transaction.atomic
def verify(user, code) -> bool:
    """A code from the app (not used before) or an unused backup code."""
    found = TwoFactor.objects.select_for_update().filter(user=user).first()
    if found is None or not found.is_on:
        return False
    step = matching_step(found.secret, code)
    if step is not None:
        if step <= found.last_step:
            return False  # already used: someone may have seen it
        found.last_step = step
        found.save(update_fields=["last_step", "updated_at"])
        return True
    typed = "".join(ch for ch in str(code) if ch.isdigit())
    if len(typed) != 8:
        return False
    for backup in BackupCode.objects.select_for_update().filter(user=user, used_at__isnull=True):
        if check_password(typed, backup.code_hash):
            backup.used_at = timezone.now()
            backup.save(update_fields=["used_at", "updated_at"])
            return True
    return False


def remember_pending(request, user, backend, next_url) -> None:
    request.session[SESSION_KEY] = {
        "user": str(user.pk),
        "backend": backend,
        "next": next_url,
        "at": time.time(),
        "tries": 0,
    }


def pending(request) -> dict | None:
    data = request.session.get(SESSION_KEY)
    if not data or time.time() - data.get("at", 0) > PENDING_SECONDS:
        request.session.pop(SESSION_KEY, None)
        return None
    return data


def failed(request, user) -> int:
    """Count a wrong code: towards this sign-in's tries and the axes lockout."""
    data = request.session.get(SESSION_KEY) or {}
    data["tries"] = data.get("tries", 0) + 1
    request.session[SESSION_KEY] = data
    user_login_failed.send(
        sender=__name__,
        credentials={"username": user.get_username()},
        request=request,
    )
    return data["tries"]


# --- requiring it -------------------------------------------------------------------


def required() -> bool:
    profile = BusinessProfile.objects.only("require_two_factor").first()
    return bool(profile and profile.require_two_factor)


class RequireTwoFactorMiddleware:
    """When Owners require two-step sign-in, people without it can only open
    the page that sets it up (and sign out)."""

    ALLOWED = {"security", "logout", "healthz"}

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated:
            return None
        name = request.resolver_match.url_name if request.resolver_match else None
        if name in self.ALLOWED or request.path.startswith(("/static/", "/media/")):
            return None
        if required() and not is_on(user):
            return redirect(f"{reverse('security')}?required=1")
        return None
