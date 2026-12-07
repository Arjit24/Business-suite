"""Leave: what views, the dashboard and other code call.

Employees come from `modules.people.services`. A day counts as a day of leave
when it's a working day and not a public holiday. Allowances run per leave
year, which starts in the month set in LeaveSettings.
"""

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Q, QuerySet, Sum
from django.utils import timezone

from core.request_cache import cached
from modules.leave.models import (
    ZERO,
    Adjustment,
    Holiday,
    LeaveRequest,
    LeaveSettings,
    LeaveType,
    TimeAway,
)
from modules.people import services as people

Status = LeaveRequest.Status
HALF = Decimal("0.5")
APPROVE = "leave.approve_leave"
MANAGE = "leave.manage_leave"

DEFAULT_TYPES = [
    # name, days a year, paid, needs approval
    ("Annual leave", Decimal("20"), True, True),
    ("Sick leave", Decimal("10"), True, False),
    ("Unpaid leave", None, False, True),
]


class LeaveError(ValueError):
    """Something can't be done; the message says why, in plain words."""


# --- settings, kinds and holidays --------------------------------------------------


def leave_settings() -> LeaveSettings:
    # Asked for by nearly every function here: read it once per request.
    return cached("leave_settings", LeaveSettings.get)


def leave_types(active_only: bool = False) -> QuerySet:
    """The kinds of leave, made with the usual ones the first time."""
    found = LeaveType.objects.filter(is_active=True) if active_only else LeaveType.objects.all()
    if found or LeaveType.objects.exists():  # `found` is kept: iterating it costs no query
        return found
    for position, (name, allowance, paid, approval) in enumerate(DEFAULT_TYPES):
        LeaveType.objects.create(
            name=name,
            allowance=allowance,
            paid=paid,
            needs_approval=approval,
            position=position,
        )
    return LeaveType.objects.filter(is_active=True) if active_only else LeaveType.objects.all()


def holidays(start: date | None = None, end: date | None = None) -> QuerySet:
    found = Holiday.objects.all()
    if start:
        found = found.filter(date__gte=start)
    if end:
        found = found.filter(date__lte=end)
    return found


# --- days and years ---------------------------------------------------------------


def days_text(value) -> str:
    """5 → "5 days", 0.5 → "½ day", 1.5 → "1½ days"."""
    if value is None:
        return "—"
    whole, half = divmod(Decimal(value) * 2, 2)
    text = (f"{int(whole)}" if whole else "") + ("½" if half else "") or "0"
    return f"{text} day" if value in (1, HALF) else f"{text} days"


def year_of(day: date | None = None, *, cfg: LeaveSettings | None = None) -> tuple[date, date]:
    """(first day, last day) of the leave year `day` falls in."""
    day = day or timezone.localdate()
    month = (cfg or leave_settings()).year_starts
    start = date(day.year if day.month >= month else day.year - 1, month, 1)
    end = date(start.year + 1, month, 1) - timedelta(days=1)
    return start, end


def year_label(start: date) -> str:
    """ "2026", or "2026–27" when the year doesn't start in January."""
    return str(start.year) if start.month == 1 else f"{start.year}–{(start.year + 1) % 100:02d}"


def count_days(
    starts_on: date, ends_on: date, *, half_day: bool = False, cfg=None, off=None
) -> Decimal:
    """Days of leave between two dates (both included): working days that
    aren't public holidays. A half day counts 0.5. `off`: the holidays'
    dates, when the caller has them already (a set covering the range)."""
    if ends_on < starts_on:
        return ZERO
    weekdays = (cfg or leave_settings()).weekdays
    if off is None:
        off = set(holidays(starts_on, ends_on).values_list("date", flat=True))
    count, day = 0, starts_on
    while day <= ends_on:
        if day.weekday() in weekdays and day not in off:
            count += 1
        day += timedelta(days=1)
    days = Decimal(count)
    return days * HALF if half_day else days


def _days_within(request: LeaveRequest, start: date, end: date, cfg, off=None) -> Decimal:
    first, last = max(request.starts_on, start), min(request.ends_on, end)
    if last < first:
        return ZERO
    if first == request.starts_on and last == request.ends_on:
        return request.days
    return count_days(first, last, half_day=request.half_day, cfg=cfg, off=off)


# --- who may do what ---------------------------------------------------------------


def is_own(user, request: LeaveRequest) -> bool:
    mine = people.employee_for(user)
    return mine is not None and mine.pk == request.employee_id


def can_approve(user, request: LeaveRequest) -> bool:
    """Approvers decide anyone's leave but their own; someone's manager (in
    People) decides their team's."""
    if is_own(user, request):
        return False
    return user.has_perm(APPROVE) or request.employee_id in people.report_ids(user)


def can_see(user, request: LeaveRequest) -> bool:
    return is_own(user, request) or can_approve(user, request) or user.has_perm(APPROVE)


def can_cancel(user, request: LeaveRequest, *, day: date | None = None) -> bool:
    if not request.is_live:
        return False
    if can_approve(user, request):
        return True
    day = day or timezone.localdate()
    # People cancel their own leave until it starts.
    return is_own(user, request) and request.starts_on > day


# --- requests ----------------------------------------------------------------------


def requests(*, employee_id=None, status=None, start=None, end=None) -> QuerySet:
    found = LeaveRequest.objects.select_related("leave_type", "decided_by")
    if employee_id is not None:
        found = found.filter(employee_id=employee_id)
    if status:
        found = found.filter(status__in=[status] if isinstance(status, str) else status)
    if start is not None:
        found = found.filter(ends_on__gte=start)
    if end is not None:
        found = found.filter(starts_on__lte=end)
    return found


@transaction.atomic
def request_leave(
    employee_id,
    leave_type: LeaveType,
    starts_on: date,
    ends_on: date,
    *,
    half_day: bool = False,
    reason: str = "",
    user=None,
) -> LeaveRequest:
    """Ask for leave, or record it for someone. It's approved straight away
    when the kind of leave needs no approval, or when an approver records it
    for someone else; otherwise it waits for approval."""
    employee = people.get_employee(employee_id)
    if employee is None:
        raise LeaveError("That person isn't in People.")
    if not leave_type.is_active:
        raise LeaveError("That kind of leave is switched off.")
    cfg = leave_settings()
    request = LeaveRequest(
        employee_id=employee.pk,
        employee_name=employee.name,
        leave_type=leave_type,
        starts_on=starts_on,
        ends_on=ends_on,
        half_day=half_day,
        reason=reason,
        requested_by=user,
    )
    request.full_clean(exclude=["days"])
    request.days = count_days(starts_on, ends_on, half_day=half_day, cfg=cfg)
    if request.days <= 0:
        raise LeaveError("Those dates are all days off already (weekends or holidays).")
    clash = requests(employee_id=employee.pk, status=LeaveRequest.LIVE).filter(
        starts_on__lte=ends_on, ends_on__gte=starts_on
    )
    if clash.exists():
        raise LeaveError(f"{employee.name} already has leave on some of those days.")
    if leave_type.is_counted:
        _check_allowance(request, cfg)
    if not leave_type.needs_approval or (
        user is not None and not is_own(user, request) and can_approve(user, request)
    ):
        request.status = Status.APPROVED
        request.decided_by = user
        request.decided_at = timezone.now()
    request.save()
    return request


def _check_allowance(request: LeaveRequest, cfg) -> None:
    """Refuse a request that needs more days than are left in any leave year it touches."""
    start, _ = year_of(request.starts_on, cfg=cfg)
    while start <= request.ends_on:
        _, end = year_of(start, cfg=cfg)
        needed = _days_within(request, start, end, cfg)
        if needed:
            left = balance(request.employee_id, request.leave_type, start, cfg=cfg)["left"]
            if needed > left:
                raise LeaveError(
                    f"That's {days_text(needed)} of {request.leave_type.name.lower()}, "
                    f"but only {days_text(left)} left for {year_label(start)}."
                )
        start = end + timedelta(days=1)


def decide(request: LeaveRequest, user, *, approve: bool, note: str = "") -> LeaveRequest:
    if request.status != Status.PENDING:
        raise LeaveError("This request has already been decided.")
    if not can_approve(user, request):
        raise LeaveError("You can't decide this request.")
    request.status = Status.APPROVED if approve else Status.DECLINED
    request.decided_by = user
    request.decided_at = timezone.now()
    request.decision_note = note[:200]
    request.save(
        update_fields=["status", "decided_by", "decided_at", "decision_note", "updated_at"]
    )
    return request


def cancel(request: LeaveRequest, user) -> LeaveRequest:
    if not can_cancel(user, request):
        raise LeaveError("This leave can't be cancelled.")
    request.status = Status.CANCELLED
    request.save(update_fields=["status", "updated_at"])
    return request


def to_decide(user) -> QuerySet:
    """Requests waiting for this user's decision."""
    found = requests(status=Status.PENDING).order_by("starts_on")
    mine = people.employee_for(user)
    if mine is not None:
        found = found.exclude(employee_id=mine.pk)
    if not user.has_perm(APPROVE):
        found = found.filter(employee_id__in=people.report_ids(user))
    return found


# --- balances ----------------------------------------------------------------------


def balance(employee_id, leave_type: LeaveType, year_start: date, *, cfg=None) -> dict:
    """Allowance, extra days, days taken (approved), waiting and left, for one
    kind of leave in one leave year."""
    cfg = cfg or leave_settings()
    start, end = year_of(year_start, cfg=cfg)
    tallies = _tallies(start, end, cfg, [leave_type], employee_id=employee_id)
    return _balance(leave_type, tallies[(employee_id, leave_type.pk)])


def balances(employee_id, year_start: date | None = None) -> list[dict]:
    cfg = leave_settings()
    start, end = year_of(year_start, cfg=cfg)
    kinds = list(leave_types(active_only=True))
    tallies = _tallies(start, end, cfg, kinds, employee_id=employee_id)
    return [_balance(kind, tallies[(employee_id, kind.pk)]) for kind in kinds]


def balance_table(year_start: date | None = None) -> dict:
    """Every current employee's days left of each counted kind of leave."""
    cfg = leave_settings()
    start, end = year_of(year_start, cfg=cfg)
    kinds = [t for t in leave_types(active_only=True) if t.is_counted]
    tallies = _tallies(start, end, cfg, kinds)
    rows = [
        {
            "employee": employee,
            "cells": [_balance(kind, tallies[(employee.pk, kind.pk)]) for kind in kinds],
        }
        for employee in people.employees()
    ]
    return {"kinds": kinds, "rows": rows, "start": start, "label": year_label(start)}


def _tallies(start: date, end: date, cfg, kinds, *, employee_id=None) -> dict:
    """{(employee id, leave type id): [extra, taken, waiting]} for the leave
    year start..end, in two queries however many people and kinds (three when
    a request crosses the year's edge: the year's holidays, looked up once)."""
    tallies = defaultdict(lambda: [ZERO, ZERO, ZERO])
    adjustments = Adjustment.objects.filter(year_start=start, leave_type__in=kinds)
    found = LeaveRequest.objects.filter(
        status__in=LeaveRequest.LIVE, ends_on__gte=start, starts_on__lte=end, leave_type__in=kinds
    )
    if employee_id is not None:
        adjustments = adjustments.filter(employee_id=employee_id)
        found = found.filter(employee_id=employee_id)
    totals = adjustments.values("employee_id", "leave_type_id").annotate(total=Sum("days"))
    for row in totals.order_by():
        tallies[(row["employee_id"], row["leave_type_id"])][0] += row["total"] or ZERO
    found = list(found)
    off = None
    if any(r.starts_on < start or r.ends_on > end for r in found):
        off = set(holidays(start, end).values_list("date", flat=True))
    for request in found:
        days = _days_within(request, start, end, cfg, off)
        tallies[(request.employee_id, request.leave_type_id)][
            1 if request.status == Status.APPROVED else 2
        ] += days
    return tallies


def _balance(leave_type: LeaveType, tally) -> dict:
    extra, taken, waiting = tally
    allowance = leave_type.allowance
    return {
        "type": leave_type,
        "allowance": allowance,
        "extra": extra,
        "total": None if allowance is None else allowance + extra,
        "taken": taken,
        "waiting": waiting,
        "left": None if allowance is None else allowance + extra - taken - waiting,
    }


def adjust(employee_id, leave_type, year_start: date, days: Decimal, reason: str, *, user=None):
    if people.get_employee(employee_id) is None:
        raise LeaveError("That person isn't in People.")
    if not days:
        raise LeaveError("Add or take off at least half a day.")
    start, _ = year_of(year_start)
    return Adjustment.objects.create(
        employee_id=employee_id,
        leave_type=leave_type,
        year_start=start,
        days=days,
        reason=reason,
        made_by=user,
    )


# --- who's off ---------------------------------------------------------------------


def off(start: date, end: date, *, with_kind: bool = False) -> QuerySet:
    """Approved leave that touches start..end, earliest first. Without the
    kind (TimeAway) unless `with_kind`, which only approvers may read."""
    if with_kind:
        found = requests(status=Status.APPROVED, start=start, end=end)
    else:
        found = TimeAway.objects.filter(ends_on__gte=start, starts_on__lte=end)
    return found.order_by("starts_on", "employee_name")


def off_by_day(start: date, days: int = 14, *, with_kind: bool = False) -> list[dict]:
    """Each day from `start` with who's off (approved leave). Nobody is listed
    on a weekend or public holiday: those days aren't leave."""
    end = start + timedelta(days=days - 1)
    cfg = leave_settings()
    holiday_names = dict(holidays(start, end).values_list("date", "name"))
    by_day = defaultdict(list)
    for request in off(start, end, with_kind=with_kind):
        day = max(request.starts_on, start)
        while day <= min(request.ends_on, end):
            by_day[day].append(request)
            day += timedelta(days=1)
    found = []
    for day in (start + timedelta(days=i) for i in range(days)):
        working = day.weekday() in cfg.weekdays and day not in holiday_names
        found.append(
            {
                "day": day,
                "off": by_day.get(day, []) if working else [],
                "working": working,
                "holiday": holiday_names.get(day, ""),
            }
        )
    return found


def summary(user, *, day: date | None = None, days=None) -> dict:
    """Who's off today and how many requests wait for `user`. `days`: what
    off_by_day() already gave from today, if the page has it."""
    day = day or timezone.localdate()
    days = days or off_by_day(day, 1)
    return {
        "off_today": len(days[0]["off"]),
        "to_decide": to_decide(user).count(),
    }


def employee_rows(page_key, instance):
    """Hook "page.extra_rows" on a People page: whether they're away. Only
    the dates, never the kind of leave (that can be private)."""
    if page_key != "people.employee" or instance is None:
        return []
    today = timezone.localdate()
    away = TimeAway.objects.filter(employee_id=instance.pk)
    now = away.filter(starts_on__lte=today, ends_on__gte=today).first()
    if now is not None:
        return [("Away", f"on leave until {now.ends_on:%a %d %b %Y}")]
    upcoming = away.filter(starts_on__gt=today).order_by("starts_on").first()
    if upcoming is not None:
        return [("Next leave", f"{upcoming.starts_on:%d %b} – {upcoming.ends_on:%d %b %Y}")]
    return []


def overlapping(request: LeaveRequest) -> QuerySet:
    """Other people's approved leave on the same days: worth seeing before approving."""
    return off(request.starts_on, request.ends_on, with_kind=True).exclude(
        Q(pk=request.pk) | Q(employee_id=request.employee_id)
    )
