"""Pages for team mode (core.team): set it up, the Neon guide, and the page
shown instead of a server error when the team database can't be reached."""

import sys
import threading
import time

from django.conf import settings
from django.contrib import messages
from django.db import DatabaseError, InterfaceError, OperationalError, connection
from django.http import HttpResponse, HttpResponseServerError
from django.shortcuts import redirect, render
from django.template import loader
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe
from django.views.defaults import server_error as django_server_error

from core import backup, team
from core.roles import Role, role_required

# A tested connection string waits here (in memory only, never in the session,
# which is on disk) until the Owner chooses to move in or join.
PENDING_SECONDS = 15 * 60
_pending: dict[str, tuple[team.Target, float]] = {}
_pending_lock = threading.Lock()


def _remember(request, target):
    with _pending_lock:
        now = time.monotonic()
        for key in [k for k, (_, at) in _pending.items() if now - at > PENDING_SECONDS]:
            del _pending[key]
        _pending[request.session.session_key] = (target, now)


def _recall(request) -> team.Target | None:
    with _pending_lock:
        found = _pending.get(request.session.session_key or "")
    if found and time.monotonic() - found[1] <= PENDING_SECONDS:
        return found[0]
    return None


def _forget(request) -> None:
    with _pending_lock:
        _pending.pop(request.session.session_key or "", None)


def _current_round_trip() -> float | None:
    try:
        with connection.cursor() as cursor:
            return team.measure(cursor, times=3)
    except DatabaseError:
        return None


@role_required(Role.OWNER)
@never_cache
@require_http_methods(["GET", "POST"])
def team_setup(request):
    """Owners connect this install to the business's own Postgres database."""
    context = {
        "available": team.is_available(),
        "on": team.is_on(),
        "config": getattr(settings, "SUITE_TEAM", None),
        "restart_needed": team.is_available() and team.restart_needed(),
        "slow_ms": team.SLOW_MS,
    }
    if request.method == "POST" and context["available"] and not context["restart_needed"]:
        action = request.POST.get("action")
        try:
            if action == "test" and not context["on"]:
                target = team.parse(request.POST.get("connection", ""))
                context["probe"] = team.probe(target)
                _remember(request, target)
            elif action in ("move_in", "join") and not context["on"]:
                target = _recall(request)
                if target is None:
                    raise team.TeamError("Test the connection again, then choose.")
                if request.POST.get("confirm") != "yes":
                    context["probe"] = team.probe(target)
                    raise team.TeamError("Tick the box to confirm.")
                if action == "move_in":
                    saved = team.move_in(target, settings.SUITE_TEAM_DIR, user=request.user)
                    context["done"] = "moved"
                    context["saved"] = saved.name
                else:
                    context["probe"] = team.join(target, settings.SUITE_TEAM_DIR)
                    context["done"] = "joined"
                context["where"] = target.where
                _forget(request)
                return render(request, "core/team_done.html", context)
            elif action == "leave" and context["on"]:
                if request.POST.get("confirm") != "yes":
                    raise team.TeamError("Tick the box to confirm.")
                team.leave(settings.SUITE_TEAM_DIR)
                return render(request, "core/team_done.html", context | {"done": "left"})
            elif action == "cancel":
                _forget(request)
                return redirect("team_setup")
        except (team.TeamError, backup.BackupError) as error:
            messages.error(request, str(error))
    if context["on"]:
        context["round_trip"] = _current_round_trip()
    return render(request, "core/team_setup.html", context)


@role_required(Role.OWNER)
@require_safe
def neon_guide(request):
    return render(request, "core/team_neon.html", {"slow_ms": team.SLOW_MS})


# --- when the database can't be reached -----------------------------------------

RETRY_SECONDS = 10


def unreachable(request) -> HttpResponse:
    """A page that needs no database, and reloads itself until it's back."""
    html = loader.get_template("core/team_unreachable.html").render(
        {"retry": RETRY_SECONDS, "where": (settings.SUITE_TEAM or {}).get("host", "")}
    )
    response = HttpResponse(html, status=503)
    response["Retry-After"] = str(RETRY_SECONDS)
    return response


def is_unreachable(error: BaseException | None) -> bool:
    return team.is_on() and isinstance(error, OperationalError | InterfaceError)


def server_error(request, *args, **kwargs):
    """handler500: in team mode, a dropped database gets the retry page
    rather than "Server error"."""
    if is_unreachable(sys.exc_info()[1]):
        try:
            return unreachable(request)
        except Exception:  # noqa: S110 - fall back to Django's plain page
            pass
    try:
        return django_server_error(request, *args, **kwargs)
    except Exception:
        return HttpResponseServerError("Server error", content_type="text/plain")
