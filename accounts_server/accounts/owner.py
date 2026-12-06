"""The Owner pages (Phase 8 step 5): sign in with the business number, see the business's
members and devices, change roles, reissue or revoke numbers, remove devices, close the account.

**Signing in.** The Owner types the business number; it is checked like the API's
``Authorization: Business`` (``services.owner_by_business_number``: failed tries per number in
the database, per-address limits in memory, no address stored or logged). The answer is a
signed cookie holding only the business id and the sign-in time (Django's signing with
``SECRET_KEY``; nothing in the database). It ends after ``ACCOUNTS_OWNER_IDLE_SECONDS``
without a page, after ``ACCOUNTS_OWNER_MAX_SECONDS`` in any case, on sign-out, and as soon
as the business is closed. The business number itself is never kept, not even in the cookie.

**Labels** are decrypted in the browser (``static/accounts/owner.js``): the sign-in form
derives the label key from the number before posting it and keeps that key in the tab's
sessionStorage. The server sends only ciphertext, and the last four characters of the number
for members without a label.

Forms are protected by Django's CSRF middleware (SameSite=Strict cookies besides); pages
are never cached or framed, and their Content-Security-Policy allows only ``/owner.js``.
"""

import functools
import time
from pathlib import Path

from django.conf import settings
from django.core import signing
from django.core.exceptions import ValidationError
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from . import numbers, ratelimit, services
from .models import Business, Device, Member
from .services import ApiError
from .signing import b64encode

COOKIE_SALT = "orvel owner pages v1"
SCRIPT = Path(__file__).parent / "static" / "accounts" / "owner.js"

# Messages shown after an action, by code (the redirect carries the code, never data).
DONE = {
    "role": "Role changed.",
    "revoked": "Number revoked. Its devices are signed out at their next check.",
    "device": "Device removed. It's signed out at its next check.",
}
ERRORS = {
    "last_owner": "A business needs at least one active Owner. Make someone else an Owner first.",
    "not_found": "That member or device isn't part of this business.",
    "bad_request": "That didn't work. Reload the page and try again.",
    "rate_limited": "Too many requests. Wait a minute and try again.",
}
SIGNED_OUT = {
    "expired": "You were signed out after a while without using the page. Sign in again.",
    "closed": "This account is closed.",
    "out": "You're signed out.",
}


def cookie_name() -> str:
    return "__Host-orvel-owner" if settings.ACCOUNTS_SECURE_COOKIES else "orvel-owner"


def _policy(response: HttpResponse) -> HttpResponse:
    response["Content-Security-Policy"] = (
        "default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; "
        "img-src 'self' data:; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    )
    # Not no-referrer: browsers then send "Origin: null" with forms, which CSRF refuses.
    response["Referrer-Policy"] = "same-origin"
    return response


def _page(request, template: str, context: dict | None = None, status: int = 200):
    context = {"referrer": "same-origin", "owner_pages": True, **(context or {})}
    return _policy(render(request, template, context, status=status))


def _set_cookie(response: HttpResponse, business_id: str, signed_in_at: int) -> None:
    value = signing.dumps({"b": business_id, "t": signed_in_at}, salt=COOKIE_SALT)
    response.set_cookie(
        cookie_name(),
        value,
        max_age=settings.ACCOUNTS_OWNER_IDLE_SECONDS,
        secure=settings.ACCOUNTS_SECURE_COOKIES,
        httponly=True,
        samesite="Strict",
    )


def _clear_cookie(response: HttpResponse) -> None:
    response.delete_cookie(cookie_name(), samesite="Strict")


def _signed_in(request) -> tuple[Business, int] | None:
    """The business of a valid sign-in cookie, or None (the reason in ``request.signed_out``)."""
    raw = request.COOKIES.get(cookie_name())
    if not raw:
        return None
    try:
        data = signing.loads(raw, salt=COOKIE_SALT, max_age=settings.ACCOUNTS_OWNER_IDLE_SECONDS)
        signed_in_at = int(data["t"])
        business = Business.objects.get(pk=data["b"])
    except (
        signing.BadSignature,
        KeyError,
        TypeError,
        ValueError,
        ValidationError,
        Business.DoesNotExist,
    ):
        request.signed_out = "expired"
        return None
    if time.time() - signed_in_at > settings.ACCOUNTS_OWNER_MAX_SECONDS:
        request.signed_out = "expired"
        return None
    if not business.is_active:
        request.signed_out = "closed"
        return None
    return business, signed_in_at


def owner_page(view):
    """Signed-in Owners only; counts against the per-address "owner" limit; never cached.
    Each answer renews the cookie's idle time."""

    @never_cache
    @functools.wraps(view)
    def wrapper(request, *args, **kwargs):
        try:
            ratelimit.hit(request, "owner")
        except ratelimit.RateLimited as error:
            response = _page(
                request, "accounts/owner_message.html", {"message": ERRORS["rate_limited"]}, 429
            )
            response["Retry-After"] = str(error.retry_after)
            return response
        found = _signed_in(request)
        if found is None:
            reason = getattr(request, "signed_out", "")
            response = redirect(f"/?signed_out={reason}" if reason else "/")
            _clear_cookie(response)
            return response
        business, signed_in_at = found
        response = view(request, business, *args, **kwargs)
        if not getattr(response, "signs_out", False):
            _set_cookie(response, str(business.id), signed_in_at)
        return _policy(response)

    return wrapper


# --- Signing in and out --------------------------------------------------------------------


def _sign_in_form(request, error: str = "", status: int = 200):
    notice = SIGNED_OUT.get(request.GET.get("signed_out", ""), "")
    context = {"error": error, "notice": notice, "website": settings.ACCOUNTS_WEBSITE_URL}
    return _page(request, "accounts/sign_in.html", context, status)


@never_cache
@require_http_methods(["GET", "POST"])
def sign_in(request):
    if request.method == "GET":
        if _signed_in(request):
            return redirect("owner_members")
        return _sign_in_form(request)
    try:
        ratelimit.hit(request, "sign_in")
        business = services.owner_by_business_number(request.POST.get("business_number", ""))
    except ratelimit.RateLimited as error:
        response = _sign_in_form(request, ERRORS["rate_limited"], status=429)
        response["Retry-After"] = str(error.retry_after)
        return response
    except ApiError as error:
        message = {
            "bad_request": "That isn't a business number. It starts with B and has 20 characters.",
            "unknown_number": "No account has that business number.",
            "revoked": "That account is closed.",
            "rate_limited": "Too many wrong tries for that number. Wait a while and try again.",
        }.get(error.code, "That didn't work. Try again.")
        response = _sign_in_form(request, message, status=error.status)
        if error.retry_after:
            response["Retry-After"] = str(error.retry_after)
        return response
    response = redirect("owner_members")
    _set_cookie(response, str(business.id), int(time.time()))
    return response


@require_POST
@owner_page
def sign_out(request, business):
    response = redirect("/?signed_out=out")
    _clear_cookie(response)
    response.signs_out = True
    return response


# --- The members page ----------------------------------------------------------------------


def _member_row(member: Member) -> dict:
    devices = sorted(member.devices.all(), key=lambda d: d.created_at)
    syncs = [d.last_sync_at for d in devices if d.last_sync_at]
    return {
        "member": member,
        "label": b64encode(bytes(member.label)) if member.label else "",
        "devices": devices,
        "active_devices": sum(1 for d in devices if d.status == Device.Status.ACTIVE),
        "last_sync": max(syncs) if syncs else None,
    }


@require_GET
@owner_page
def members(request, business):
    listed = business.members.prefetch_related("devices").order_by("created_at", "id")
    rows = [_member_row(m) for m in listed]
    rows.sort(key=lambda r: r["member"].status != Member.Status.ACTIVE)  # active first
    return render(
        request,
        "accounts/members.html",
        {
            "referrer": "same-origin",
            "owner_pages": True,
            "business": business,
            "rows": rows,
            "roles": Member.Role.choices,
            "done": DONE.get(request.GET.get("done", ""), ""),
            "error": ERRORS.get(request.GET.get("error", ""), ""),
        },
    )


def _act(action):
    """Run an Owner action; back to the members page with a message code."""
    try:
        action()
    except ApiError as error:
        code = error.code if error.code in ERRORS else "bad_request"
        return redirect(f"/members?error={code}")
    return None


@require_POST
@owner_page
def change_role(request, business, member_id):
    role = request.POST.get("role")
    if role not in Member.Role.values:
        return redirect("/members?error=bad_request")
    failed = _act(lambda: services.update_member(business, member_id, {"role": role}))
    return failed or redirect("/members?done=role")


@require_POST
@owner_page
def revoke(request, business, member_id):
    change = {"status": Member.Status.REVOKED}
    failed = _act(lambda: services.update_member(business, member_id, change))
    return failed or redirect("/members?done=revoked")


@require_POST
@owner_page
def reissue(request, business, member_id):
    try:
        member, number = services.reissue(business, member_id)
    except ApiError as error:
        return redirect(f"/members?error={error.code if error.code in ERRORS else 'bad_request'}")
    return render(
        request,
        "accounts/reissued.html",
        {
            "referrer": "same-origin",
            "owner_pages": True,
            "row": _member_row(member),
            "number": numbers.display(number),
        },
    )


@require_POST
@owner_page
def remove_device(request, business, device_id):
    failed = _act(lambda: services.revoke_device(business, device_id))
    return failed or redirect("/members?done=device")


@require_http_methods(["GET", "POST"])
@owner_page
def close(request, business):
    context = {"referrer": "same-origin", "owner_pages": True, "business": business}
    if request.method == "GET":
        return render(request, "accounts/close.html", context)
    # Typing the business number again guards against a slip; wrong tries count as usual.
    try:
        ratelimit.hit(request, "sign_in")
        typed = services.owner_by_business_number(request.POST.get("business_number", ""))
    except (ApiError, ratelimit.RateLimited):
        typed = None
    if typed is None or typed.pk != business.pk:
        context["error"] = "That isn't this account's business number. Nothing was closed."
        return render(request, "accounts/close.html", context, status=400)
    services.close_business(business)
    response = render(request, "accounts/closed.html", context)
    _clear_cookie(response)
    response.signs_out = True
    return response


# --- The script, and CSRF failures ---------------------------------------------------------


@require_GET
def script(request):
    """``owner.js``, served by the app itself (no static files server, no CDN)."""
    response = HttpResponse(SCRIPT.read_bytes(), content_type="text/javascript; charset=utf-8")
    response["Cache-Control"] = "public, max-age=300"
    return response


def csrf_failure(request, reason=""):
    response = _page(
        request,
        "accounts/owner_message.html",
        {
            "message": "This form expired or came from somewhere else. Go back, reload the "
            "page and try again."
        },
        status=403,
    )
    return response


def page_not_found(request) -> HttpResponse:
    return _page(request, "accounts/owner_message.html", {"message": "No such page."}, 404)
