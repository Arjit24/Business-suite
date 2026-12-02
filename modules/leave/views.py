from datetime import date, timedelta

from django.contrib import messages
from django.contrib.auth.decorators import permission_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from modules.leave import services
from modules.leave.forms import (
    AdjustmentForm,
    DecideForm,
    HolidayForm,
    LeaveTypeForm,
    RequestForm,
    SettingsForm,
)
from modules.leave.models import Holiday, LeaveRequest, LeaveType
from modules.people import services as people

REQUEST = "leave.request_leave"
APPROVE = services.APPROVE
MANAGE = services.MANAGE


def _year(request) -> date:
    try:
        return services.year_of(date.fromisoformat(request.GET.get("year", "")))[0]
    except ValueError:
        return services.year_of()[0]


def _year_links(start: date) -> dict:
    return {
        "label": services.year_label(start),
        "previous": services.year_of(start - timedelta(days=1))[0],
        "next": services.year_of(start + timedelta(days=366))[0],
        "this": services.year_of()[0],
        "start": start,
    }


@permission_required(REQUEST, raise_exception=True)
@require_safe
def my_leave(request):
    me = people.employee_for(request.user)
    start = _year(request)
    _, end = services.year_of(start)
    return render(
        request,
        "leave/my_leave.html",
        {
            "me": me,
            "year": _year_links(start),
            "balances": services.balances(me.pk, start) if me else [],
            "requests": services.requests(employee_id=me.pk, start=start, end=end) if me else [],
            "to_decide": services.to_decide(request.user).count(),
        },
    )


def _who_for(user) -> list:
    """Whose leave this user may ask for or record: themselves, their team,
    or (approvers) anyone."""
    if user.has_perm(APPROVE):
        return list(people.employees())
    me = people.employee_for(user)
    team = list(people.employees().filter(pk__in=people.report_ids(user)))
    return ([me] if me else []) + team


@permission_required(REQUEST, raise_exception=True)
@require_http_methods(["GET", "POST"])
def request_create(request):
    request.menu_path = "/leave/"
    who = _who_for(request.user)
    if not who:
        messages.info(
            request,
            "Your account isn't linked to a staff record yet, so you can't ask for leave. "
            "Ask a Manager to link it in People.",
        )
        return redirect("leave:index")
    me = people.employee_for(request.user)
    initial = {"employee": str(me.pk)} if me else {}
    form = RequestForm(request.POST or None, employees=who, initial=initial)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            made = services.request_leave(
                data["employee"],
                data["leave_type"],
                data["starts_on"],
                data["ends_on"],
                half_day=data["half_day"],
                reason=data["reason"],
                user=request.user,
            )
        except services.LeaveError as error:
            form.add_error(None, str(error))
        else:
            if made.status == LeaveRequest.Status.APPROVED:
                messages.success(
                    request, f"Recorded {services.days_text(made.days)} of {made.leave_type}."
                )
            else:
                messages.success(request, "Your request is waiting for approval.")
            return redirect(made)
    return render(request, "leave/request_form.html", {"form": form})


def _visible(request, pk) -> LeaveRequest:
    leave = get_object_or_404(
        LeaveRequest.objects.select_related("leave_type", "decided_by", "requested_by"), pk=pk
    )
    if not services.can_see(request.user, leave):
        raise Http404
    return leave


@permission_required(REQUEST, raise_exception=True)
@require_safe
def request_detail(request, pk):
    leave = _visible(request, pk)
    request.menu_path = "/leave/" if services.is_own(request.user, leave) else "/leave/approvals/"
    approver = services.can_approve(request.user, leave)
    start, _ = services.year_of(leave.starts_on)
    return render(
        request,
        "leave/request.html",
        {
            "leave": leave,
            "can_decide": approver and leave.status == LeaveRequest.Status.PENDING,
            "can_cancel": services.can_cancel(request.user, leave),
            "overlapping": services.overlapping(leave) if approver else [],
            "balance": services.balance(leave.employee_id, leave.leave_type, start)
            if leave.leave_type.is_counted
            else None,
            "year_label": services.year_label(start),
            "form": DecideForm(),
        },
    )


@permission_required(REQUEST, raise_exception=True)
@require_POST
def request_decide(request, pk):
    leave = _visible(request, pk)
    form = DecideForm(request.POST)
    note = form.cleaned_data["note"] if form.is_valid() else ""
    approve = request.POST.get("decision") == "approve"
    try:
        services.decide(leave, request.user, approve=approve, note=note)
    except services.LeaveError as error:
        messages.error(request, str(error))
    else:
        messages.success(request, "Approved." if approve else "Declined.")
    return redirect(leave)


@permission_required(REQUEST, raise_exception=True)
@require_POST
def request_cancel(request, pk):
    leave = _visible(request, pk)
    try:
        services.cancel(leave, request.user)
    except services.LeaveError as error:
        messages.error(request, str(error))
    else:
        messages.success(request, "Cancelled.")
    return redirect(leave)


@permission_required(REQUEST, raise_exception=True)
@require_safe
def approvals(request):
    return render(
        request,
        "leave/approvals.html",
        {
            "waiting": services.to_decide(request.user),
            "approver": request.user.has_perm(APPROVE) or bool(people.report_ids(request.user)),
        },
    )


@permission_required(REQUEST, raise_exception=True)
@require_safe
def team(request):
    """Who's off over the next two weeks. The kind of leave is shown only to
    approvers: sick leave is nobody else's business."""
    try:
        start = date.fromisoformat(request.GET.get("from", ""))
    except ValueError:
        start = timezone.localdate()
    return render(
        request,
        "leave/team.html",
        {
            "days": services.off_by_day(start, 14, with_kind=request.user.has_perm(APPROVE)),
            "start": start,
            "previous": start - timedelta(days=14),
            "next": start + timedelta(days=14),
            "today": timezone.localdate(),
            "show_kind": request.user.has_perm(APPROVE),
        },
    )


@permission_required(APPROVE, raise_exception=True)
@require_safe
def balances(request):
    start = _year(request)
    return render(
        request,
        "leave/balances.html",
        {
            "table": services.balance_table(start),
            "year": _year_links(start),
            "form": AdjustmentForm() if request.user.has_perm(MANAGE) else None,
        },
    )


@permission_required(MANAGE, raise_exception=True)
@require_POST
def adjust(request):
    form = AdjustmentForm(request.POST)
    start = _year(request)
    if form.is_valid():
        data = form.cleaned_data
        try:
            services.adjust(
                data["employee"],
                data["leave_type"],
                start,
                data["days"],
                data["reason"],
                user=request.user,
            )
        except services.LeaveError as error:
            messages.error(request, str(error))
        else:
            messages.success(request, f"Allowance changed for {services.year_label(start)}.")
    else:
        for errors in form.errors.values():
            for error in errors:
                messages.error(request, error)
    return redirect(f"{reverse('leave:balances')}?year={start.isoformat()}")


@permission_required(MANAGE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def leave_settings(request):
    cfg = services.leave_settings()
    form = SettingsForm(
        request.POST if request.POST.get("form") == "settings" else None, instance=cfg
    )
    holiday_form = HolidayForm(request.POST if request.POST.get("form") == "holiday" else None)
    if request.method == "POST":
        if form.is_bound and form.is_valid():
            form.save()
            messages.success(request, "Leave settings saved.")
            return redirect("leave:settings")
        if holiday_form.is_bound and holiday_form.is_valid():
            holiday_form.save()
            messages.success(request, f"Added {holiday_form.instance}.")
            return redirect("leave:settings")
    today = timezone.localdate()
    return render(
        request,
        "leave/settings.html",
        {
            "form": form,
            "holiday_form": holiday_form,
            "types": services.leave_types(),
            "holidays": services.holidays(start=today - timedelta(days=31)),
        },
    )


@permission_required(MANAGE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def type_edit(request, pk=None):
    kind = get_object_or_404(LeaveType, pk=pk) if pk else None
    form = LeaveTypeForm(request.POST or None, instance=kind)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, f"Saved {form.instance.name}.")
        return redirect("leave:settings")
    return render(request, "leave/type_form.html", {"form": form, "kind": kind})


@permission_required(MANAGE, raise_exception=True)
@require_POST
def holiday_delete(request, pk):
    holiday = get_object_or_404(Holiday, pk=pk)
    holiday.delete()
    messages.success(request, f"Removed {holiday.name}.")
    return redirect("leave:settings")
