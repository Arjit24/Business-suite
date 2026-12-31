"""Settings → Updates: this version, the newest one, and the daily check."""

from django.conf import settings
from django.contrib import messages
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from core import audit, updates
from core.models import AuditEntry
from core.roles import Role, role_required


@role_required(Role.OWNER)
@require_http_methods(["GET", "POST"])
def updates_page(request):
    configured = bool(settings.SUITE_UPDATE_URL)
    if request.method == "POST" and configured:
        if request.POST.get("action") == "check":
            result = updates.check(force=True)
            if result:
                messages.success(request, "Checked just now.")
            elif result is False:
                messages.error(request, "Couldn't check. Try again later.")
        else:
            was, now = updates.is_on(), request.POST.get("enabled") == "on"
            if was != now:
                updates.set_enabled(now)
                audit.record(
                    AuditEntry.Action.UPDATE,
                    object_type="updates",
                    object_label="Daily check for a newer version",
                    changes={"enabled": [was, now]},
                )
            messages.success(request, "Saved.")
        return redirect("updates")
    return render(
        request,
        "core/updates.html",
        {
            "configured": configured,
            "on": updates.is_on(),
            "newest": updates.state().get("version"),
            "checked_at": updates.checked_at(),
            "update": updates.available(),
        },
    )
