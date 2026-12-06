"""Pages for Orvel accounts (core.orvel_account): the member number on a
person's first sign-in on this computer, and "Check now"."""

from django.contrib import messages
from django.contrib.auth import logout
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods, require_POST

from core import orvel_account


@require_http_methods(["GET", "POST"])
def member(request):
    """First sign-in on this computer: the person's member number."""
    if orvel_account.status(request.user).kind != orvel_account.NEEDS_MEMBER:
        return redirect("home")
    need_password = not orvel_account.can_enrol_without_password(request.user)
    error = ""
    if request.method == "POST":
        try:
            orvel_account.enrol(
                request.user,
                request.POST.get("member_number", ""),
                request.POST.get("password") if need_password else None,
            )
        except orvel_account.Revoked as problem:
            error = str(problem)
        except orvel_account.AccountError as problem:
            error = str(problem)
        else:
            messages.success(request, "This computer is linked to your Orvel account.")
            return redirect("home")
    return render(
        request,
        "registration/account_member.html",
        {"error": error, "need_password": need_password},
    )


def _back(request) -> str:
    target = request.POST.get("next") or request.headers.get("Referer") or ""
    if url_has_allowed_host_and_scheme(target, {request.get_host()}):
        return target
    return "/"


@require_POST
def check(request):
    """ "Check now": sync this person's account straight away."""
    if not orvel_account.is_linked():
        raise Http404
    password = request.POST.get("password", "")
    if password and not orvel_account.key_is_open(request.user):
        # After a restart the device key is locked again: open it with the password.
        if not request.user.check_password(password):
            messages.error(request, "That password isn't right.")
            return redirect(_back(request))
        orvel_account.signed_in(request.user, password)
    try:
        orvel_account.refresh(request.user.pk)
    except orvel_account.Revoked:
        logout(request)
        messages.error(
            request,
            "Your Orvel member number was switched off, so you've been signed out on this "
            "computer. Ask your Owner if that's a mistake.",
        )
        return redirect("login")
    except orvel_account.AccountError as problem:
        messages.error(request, str(problem))
    else:
        messages.success(request, "Your Orvel account is checked. You can keep working.")
    return redirect(_back(request))
