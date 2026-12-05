"""The one web page before step 5's Owner pages: ``/new``, creating an Orvel account.

The app's setup page opens it in the system browser. The visitor passes Cloudflare
Turnstile (spam protection, no personal data), the server makes the business and its first
Owner (``services.create_business``, as ``POST /v1/businesses``), and the page shows the
business number and the Owner's member number once. The Owner types the member number into
the app, which enrols that computer itself (``POST /v1/devices``).

No cookies or sessions, so nothing for CSRF to protect: a forged post would only make an
empty business that nobody holds the numbers of, and Turnstile stops that in bulk. The
answer is never cached, shown in no frame, and the only script allowed is Cloudflare's
widget and a one-line print button (by nonce).
"""

import secrets

from django.conf import settings
from django.http import HttpResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt

from . import numbers, ratelimit, services, turnstile

TURNSTILE_SCRIPT = "https://challenges.cloudflare.com/turnstile/v0/api.js"


def _page(request, template: str, context: dict, status: int = 200) -> HttpResponse:
    nonce = secrets.token_urlsafe(16)
    response = render(request, template, {**context, "nonce": nonce}, status=status)
    response["Content-Security-Policy"] = (
        "default-src 'none'; "
        f"script-src 'nonce-{nonce}' https://challenges.cloudflare.com; "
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
    _business, business_number, _owner, owner_number = services.create_business()
    return _page(
        request,
        "accounts/created.html",
        {
            "business_number": numbers.display(business_number),
            "member_number": numbers.display(owner_number),
        },
        status=201,
    )
