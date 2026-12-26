"""Orvel accounts in each request (core.orvel_account): no server calls here.

`AccountMiddleware`, for a signed-in person on a linked install:
- revoked on this computer → signed out, with a message;
- not enrolled here yet → the member-number page (`account_member`);
- read-only (token over 14 days old, or the clock went back) → pages open,
  but unsafe methods are refused with a page that says so, except signing in
  and out, the account pages, changing a password and unlocking keys.
  A form that was open is not lost: the refusal says to go back, and HTMX
  requests are answered without swapping anything.

`banner` (a context processor) gives templates/base.html the warning banner.
"""

from django.contrib import messages
from django.contrib.auth import logout
from django.shortcuts import redirect, render
from django.utils import timezone

from core import orvel_account

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})
# Pages that work in every state (sign-in, sign-out, enrol, check now).
ALWAYS = frozenset(
    {"login", "logout", "two_factor", "account_member", "account_check", "healthz", "setup"}
)
# Unsafe requests still allowed while read-only: nothing here saves business data.
WHILE_READ_ONLY = ALWAYS | {"password_change", "unlock"}


def saves_nothing(view):
    """Mark a view that takes a POST but only works something out (a live total),
    so it's still allowed while read-only."""
    view.saves_nothing = True
    return view


def _name(request) -> str | None:
    match = getattr(request, "resolver_match", None)
    return match.view_name if match else None


class AccountMiddleware:
    """Goes after the sign-in, two-step and password-change middleware."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated or not orvel_account.is_on():
            return None
        if request.path.startswith(("/static/", "/media/")):
            return None
        state = orvel_account.status(user)
        request.orvel_account = state
        if state.kind == orvel_account.OFF:
            return None
        orvel_account.touch(user.pk)
        orvel_account.note_time()
        name = _name(request)
        if state.kind == orvel_account.REVOKED:
            logout(request)
            messages.error(
                request,
                "Your Orvel member number was switched off, so you've been signed out on "
                "this computer. Ask your Owner if that's a mistake.",
            )
            return redirect("login")
        if state.kind == orvel_account.NEEDS_MEMBER:
            if name in ALWAYS or name == "password_change":
                return None
            return redirect("account_member")
        if (
            state.read_only
            and request.method not in SAFE_METHODS
            and name not in WHILE_READ_ONLY
            and not getattr(view_func, "saves_nothing", False)
        ):
            return read_only_refusal(request, state)
        return None


def read_only_refusal(request, state):
    if request.headers.get("HX-Request"):
        response = render(request, "core/_read_only_htmx.html", {"account": state}, status=409)
        response["HX-Reswap"] = "none"  # leave the page (and what's typed in it) as it is
        response["HX-Trigger"] = "orvel-read-only"
        return response
    return render(request, "core/read_only.html", {"account": state}, status=409)


def banner(request):
    """The account banner for base.html: {"orvel_account": Status} or nothing."""
    state = getattr(request, "orvel_account", None)
    if state is None or not state.banner:
        return {}
    until = state.read_only_from
    return {
        "orvel_account": state,
        "orvel_account_until": timezone.localtime(until) if until else None,
        "orvel_account_needs_password": not orvel_account.key_is_open(request.user),
    }
