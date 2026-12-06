from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST, require_safe

from guide import steps as guide_steps
from guide.models import Dismissal


@require_safe
def page(request):
    """Getting started: the whole checklist, done or not, and the switch that
    shows or hides it on the dashboard."""
    found = guide_steps.summary(guide_steps.steps_for(request.user))
    return render(
        request,
        "guide/page.html",
        {"guide": found, "hidden": guide_steps.is_hidden(request.user)},
    )


@require_safe
def card(request):
    """The guide on the dashboard (loaded once the page shows), or nothing."""
    found = guide_steps.guide_for(request.user, request.session)
    if found is None:
        return HttpResponse("")
    return render(request, "guide/_card.html", {"guide": found})


@require_POST
def hide(request):
    Dismissal.objects.get_or_create(user=request.user)
    messages.info(
        request, "The guide is hidden. Getting started, in your account menu, brings it back."
    )
    return redirect("home")


@require_POST
def show(request):
    request.session.pop(guide_steps.FINISHED_KEY, None)
    for dismissal in Dismissal.objects.filter(user=request.user):
        dismissal.delete()  # one by one, so the audit log sees it
    messages.success(request, "The guide is back on your dashboard.")
    return redirect("home")
