"""``/new``, creating an Orvel account (the Owner pages are ``accounts.owner``).

The app's setup page opens it in the system browser. The visitor passes Cloudflare
Turnstile (spam protection, no personal data), the server makes the business and its first
Owner (``services.create_business``, as ``POST /v1/businesses``), and the page shows the
business number and the Owner's member number once. The Owner types the member number into
the app, which enrols that computer itself (``POST /v1/devices``). The same page offers a
website password and name (``accounts.owner.set_password``, with a reset ticket).

No sessions, so nothing for CSRF to protect in creating: a forged post would only make an
empty business that nobody holds the numbers of, and Turnstile stops that in bulk. The
answer is never cached, shown in no frame, and the only scripts allowed are Cloudflare's
widget and ``/owner.js``.
"""

import secrets

from django.conf import settings
from django.http import HttpResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt

from . import numbers, owner, ratelimit, services, turnstile

TURNSTILE_SCRIPT = "https://challenges.cloudflare.com/turnstile/v0/api.js"


def _page(request, template: str, context: dict, status: int = 200) -> HttpResponse:
    nonce = secrets.token_urlsafe(16)
    response = render(request, template, {**context, "nonce": nonce}, status=status)
    response["Content-Security-Policy"] = (
        "default-src 'none'; "
        f"script-src 'self' 'nonce-{nonce}' https://challenges.cloudflare.com; "
        "frame-src https://challenges.cloudflare.com; "
        "connect-src https://challenges.cloudflare.com; "
        "style-src 'unsafe-inline'; img-src 'self' data:; "
        "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    )
    return response


def _form(request, error: str = "", status: int = 200) -> HttpResponse:
    return _page(
        request,
        "accounts/new.html",
        {
            "error": error,
            "turnstile": settings.ACCOUNTS_TURNSTILE_REQUIRED,
            "site_key": settings.ACCOUNTS_TURNSTILE_SITE_KEY,
            "turnstile_script": TURNSTILE_SCRIPT,
        },
        status=status,
    )


@csrf_exempt
@never_cache
def new_account(request):
    if request.method == "GET":
        return _form(request)
    if request.method != "POST":
        response = HttpResponse(status=405)
        response["Allow"] = "GET, POST"
        return response
    try:
        ratelimit.hit(request, "create_business")
    except ratelimit.RateLimited as error:
        minutes = max(1, round(error.retry_after / 60))
        response = _form(
            request,
            f"Too many new accounts from here. Try again in {minutes} minutes.",
            status=429,
        )
        response["Retry-After"] = str(error.retry_after)
        return response
    try:
        turnstile.check(request.POST.get("cf-turnstile-response"))
    except turnstile.TurnstileFailed:
        return _form(request, "The spam check didn't pass. Please try again.", status=403)
    business, business_number, _owner, owner_number = services.create_business()
    response = _page(
        request,
        "accounts/created.html",
        {
            "business_number": numbers.display(business_number),
            "member_number": numbers.display(owner_number),
            "owner_pages": True,  # loads /owner.js: copy, print and the password form
            "referrer": "same-origin",  # the password form posts with a CSRF token
            **owner.password_form_context(business, owner.reset_ticket(business)),
        },
        status=201,
    )
    # Not no-referrer: browsers then send "Origin: null" with forms, which CSRF refuses.
    response["Referrer-Policy"] = "same-origin"
    return response
