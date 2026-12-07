import datetime

from django.contrib import messages
from django.contrib.auth.decorators import permission_required
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from core.periods import PERIODS, add_months, period
from modules.crm import services
from modules.crm.forms import ActivityForm, DealForm, LeadForm, StageForm
from modules.crm.models import Activity, Deal, Stage

VIEW = "crm.view_crm"
MANAGE = "crm.manage_crm"
PIPELINE = "crm.manage_pipeline"
PAGE_SIZE = 50


def _day(request, name):
    try:
        return datetime.date.fromisoformat(request.GET.get(name, ""))
    except ValueError:
        return None


def _back(request, fallback):
    target = request.POST.get("next") or request.GET.get("next")
    if target and url_has_allowed_host_and_scheme(target, {request.get_host()}):
        return redirect(target)
    return redirect(fallback)


@permission_required(VIEW, raise_exception=True)
@require_safe
def board(request):
    template = "crm/_board.html" if request.headers.get("HX-Request") else "crm/board.html"
    return render(
        request,
        template,
        {
            "columns": services.board(),
            "summary": services.pipeline_summary(),
            "stages": services.stages(),
            "section": "board",
        },
    )


FUNNEL_PERIODS = [("last_12_months", "Last 12 months"), *PERIODS, ("all", "Since the start")]


@permission_required(VIEW, raise_exception=True)
@require_safe
def funnel(request):
    """Deals made in a period and how far they got."""
    key = request.GET.get("period", "last_12_months")
    today = timezone.localdate()
    if key == "last_12_months":
        first, after = add_months(today.replace(day=1), -11), None
        label = "the last 12 months"
    elif key == "all":
        first = after = None
        label = "all time"
    else:
        if key not in dict(PERIODS) or key == "custom":
            key = "this_month"
        first, after, label = period(key, today=today)
        label = dict(PERIODS)[key].lower()
    return render(
        request,
        "crm/funnel.html",
        {
            "funnel": services.funnel(first, after, detail=True),
            "period": key,
            "periods": FUNNEL_PERIODS,
            "label": label,
            "section": "funnel",
        },
    )


@permission_required(VIEW, raise_exception=True)
@require_safe
def deal_list(request):
    q = request.GET.get("q", "")
    mine = request.GET.get("mine") == "1"
    # From a funnel step: the deals it counts (any state), made in its period.
    reached = request.GET.get("reached") or None
    made_from, made_before = _day(request, "made_from"), _day(request, "made_before")
    state = request.GET.get("state", "all" if reached else "open")
    found = services.deals(
        query=q,
        state=state,
        owner=request.user if mine else None,
        reached=reached,
        made_from=made_from,
        made_before=made_before,
    )
    step = None
    if reached:
        names = {str(s.pk): s.name for s in services.stages()}
        step = "Won" if reached == "won" else names.get(reached)
    page = Paginator(found, PAGE_SIZE).get_page(request.GET.get("page"))
    query = request.GET.copy()
    query.pop("page", None)
    return render(
        request,
        "crm/deals.html",
        {
            "page": page,
            "state": state,
            "q": q,
            "mine": mine,
            "query": query.urlencode(),
            "reached": reached,
            "step": step,
            "made_from": made_from,
            "made_before": made_before,
            "made_until": made_before - datetime.timedelta(days=1) if made_before else None,
            "section": "deals",
        },
    )


@permission_required(VIEW, raise_exception=True)
@require_safe
def deal_detail(request, pk):
    deal = get_object_or_404(Deal.objects.select_related("stage", "contact", "owner"), pk=pk)
    return render(
        request,
        "crm/deal.html",
        {
            "deal": deal,
            "activities": deal.activities.select_related("assigned_to"),
            "stages": services.stages(),
            "quote": services.quote_for(deal),
            "orders_on": services.orders_on(),
            "activity_form": ActivityForm(initial={"deal": deal, "assigned_to": request.user}),
            "section": "deals",
        },
    )


@permission_required(MANAGE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def deal_edit(request, pk=None):
    deal = get_object_or_404(Deal, pk=pk) if pk else None
    initial = (
        {}
        if deal
        else {
            "stage": services.first_stage(),
            "owner": request.user,
            "contact": request.GET.get("contact"),
        }
    )
    form = DealForm(request.POST or None, instance=deal, initial=initial)
    if request.method == "POST" and form.is_valid():
        if deal is None:
            data = dict(form.cleaned_data)
            saved = services.create_deal(**data)
        else:
            saved = services.save_deal(form.save(commit=False))
        messages.success(request, f"Saved {saved}.")
        return redirect(saved)
    return render(request, "crm/deal_form.html", {"form": form, "deal": deal, "section": "deals"})


@permission_required(MANAGE, raise_exception=True)
@require_POST
def deal_move(request, pk):
    deal = get_object_or_404(Deal, pk=pk)
    stage = get_object_or_404(Stage, pk=request.POST.get("stage"))
    services.move_deal(deal, stage)
    if request.headers.get("HX-Request"):
        return render(
            request,
            "crm/_board.html",
            {
                "columns": services.board(),
                "summary": services.pipeline_summary(),
                "stages": services.stages(),
            },
        )
    messages.success(request, f"{deal} moved to {stage}.")
    return _back(request, deal)


@permission_required(MANAGE, raise_exception=True)
@require_POST
def deal_quote(request, pk):
    deal = get_object_or_404(Deal, pk=pk)
    try:
        quote = services.make_quote(deal, user=request.user)
    except services.CrmError as error:
        messages.error(request, str(error))
        return redirect(deal)
    messages.success(request, f"Made {quote['label']}. Add its lines and send it.")
    return redirect(quote["url"])


@permission_required(PIPELINE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def deal_delete(request, pk):
    deal = get_object_or_404(Deal, pk=pk)
    if request.method == "POST":
        deal.delete()
        messages.success(request, f"Deleted {deal}.")
        return redirect("crm:board")
    return render(request, "crm/deal_delete.html", {"deal": deal})


# --- leads ------------------------------------------------------------------


@permission_required(VIEW, raise_exception=True)
@require_safe
def lead_list(request):
    q = request.GET.get("q", "")
    page = Paginator(services.leads(q), PAGE_SIZE).get_page(request.GET.get("page"))
    return render(request, "crm/leads.html", {"page": page, "q": q, "section": "leads"})


@permission_required(MANAGE, raise_exception=True)
@permission_required("contacts.manage_contacts", raise_exception=True)
@require_http_methods(["GET", "POST"])
def lead_create(request):
    form = LeadForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        contact, deal = services.add_lead(owner=request.user, **form.cleaned_data)
        messages.success(request, f"Added {contact} as a lead.")
        return redirect(deal or "crm:leads")
    return render(request, "crm/lead_form.html", {"form": form, "section": "leads"})


# --- activities -------------------------------------------------------------


@permission_required(VIEW, raise_exception=True)
@require_safe
def follow_up_list(request):
    everyone = request.GET.get("who") == "all"
    done = request.GET.get("done") == "1"
    found = services.follow_ups(user=None if everyone else request.user, include_done=done)
    page = Paginator(found, PAGE_SIZE).get_page(request.GET.get("page"))
    return render(
        request,
        "crm/follow_ups.html",
        {"page": page, "everyone": everyone, "done": done, "section": "follow_ups"},
    )


@permission_required(MANAGE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def activity_edit(request, pk=None):
    activity = get_object_or_404(Activity, pk=pk) if pk else None
    initial = (
        {}
        if activity
        else {
            "deal": request.GET.get("deal"),
            "contact": request.GET.get("contact"),
            "assigned_to": request.user,
        }
    )
    form = ActivityForm(request.POST or None, instance=activity, initial=initial)
    if request.method == "POST" and form.is_valid():
        if activity is None:
            try:
                saved = services.create_activity(**form.cleaned_data)
            except services.CrmError as error:
                form.add_error(None, str(error))
                return render(request, "crm/activity_form.html", {"form": form})
        else:
            saved = form.save()
        messages.success(request, f"Saved {saved}.")
        return _back(request, saved.deal or "crm:follow_ups")
    return render(
        request,
        "crm/activity_form.html",
        {"form": form, "activity": activity, "section": "follow_ups"},
    )


@permission_required(MANAGE, raise_exception=True)
@require_POST
def activity_done(request, pk):
    activity = get_object_or_404(Activity, pk=pk)
    services.mark_done(activity, done=request.POST.get("undo") != "1")
    return _back(request, "crm:follow_ups")


@permission_required(MANAGE, raise_exception=True)
@require_POST
def activity_delete(request, pk):
    activity = get_object_or_404(Activity, pk=pk)
    activity.delete()
    messages.success(request, f"Deleted {activity}.")
    return _back(request, "crm:follow_ups")


# --- stages -----------------------------------------------------------------


@permission_required(PIPELINE, raise_exception=True)
@require_safe
def stage_list(request):
    return render(request, "crm/stages.html", {"stages": services.stages(), "section": "stages"})


@permission_required(PIPELINE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def stage_edit(request, pk=None):
    stage = get_object_or_404(Stage, pk=pk) if pk else None
    form = StageForm(request.POST or None, instance=stage)
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        messages.success(request, f"Saved {saved}.")
        return redirect("crm:stages")
    return render(request, "crm/stage_form.html", {"form": form, "stage": stage})


@permission_required(PIPELINE, raise_exception=True)
@require_POST
def stage_delete(request, pk):
    stage = get_object_or_404(Stage, pk=pk)
    if services.stage_in_use(stage):
        messages.error(request, f"{stage} has deals. Move them to another stage first.")
    else:
        stage.delete()
        messages.success(request, f"Deleted {stage}.")
    return redirect("crm:stages")
