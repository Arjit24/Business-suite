"""Projects: what other code (views, the dashboard, other modules) calls.

Contacts are reached through `contacts.services`; invoices are made through
`orders.services` and only when Orders is on.
"""

from collections import defaultdict
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, Q, QuerySet, Sum
from django.utils import timezone

from core import modules
from modules.projects.models import ZERO, Project, Task, TimeEntry


class ProjectError(ValueError):
    """Something can't be done; the message says why, in plain words."""


def _hours(value) -> Decimal:
    return Decimal(value or 0).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _check(instance, exclude=None):
    try:
        instance.full_clean(exclude=exclude)
    except ValidationError as error:
        raise ProjectError(" ".join(error.messages)) from error


# --- projects -----------------------------------------------------------------


def projects(query: str = "", *, status: str = "open") -> QuerySet:
    """Projects with their task counts and hours. `status`: "open", "all" or
    one of Project.Status."""
    found = Project.objects.select_related("contact", "owner").annotate(
        task_count=Count("tasks", distinct=True),
        done_count=Count("tasks", filter=Q(tasks__status=Task.Status.DONE), distinct=True),
    )
    if status == "open":
        found = found.filter(
            status__in=[Project.Status.PLANNED, Project.Status.ACTIVE, Project.Status.ON_HOLD]
        )
    elif status in Project.Status.values:
        found = found.filter(status=status)
    query = query.strip()
    if query:
        found = found.filter(
            Q(name__icontains=query) | Q(code__icontains=query) | Q(contact__name__icontains=query)
        )
    return found


def hours_by_project(project_ids) -> dict:
    """{project id: {"hours", "billable", "unbilled"}} for a list of projects."""
    rows = (
        TimeEntry.objects.filter(project_id__in=list(project_ids), started_at__isnull=True)
        .values("project_id")
        .annotate(
            total=Sum("hours"),
            billable_total=Sum("hours", filter=Q(billable=True)),
            unbilled_total=Sum("hours", filter=Q(billable=True, invoice_id__isnull=True)),
        )
    )
    return {
        row["project_id"]: {
            "hours": _hours(row["total"]),
            "billable": _hours(row["billable_total"]),
            "unbilled": _hours(row["unbilled_total"]),
        }
        for row in rows
    }


def summary(project: Project) -> dict:
    """Numbers for a project's page."""
    hours = hours_by_project([project.pk]).get(
        project.pk, {"hours": ZERO, "billable": ZERO, "unbilled": ZERO}
    )
    tasks = project.tasks.aggregate(
        total=Count("id"),
        done=Count("id", filter=Q(status=Task.Status.DONE)),
        overdue=Count(
            "id",
            filter=Q(due_date__lt=timezone.localdate()) & ~Q(status=Task.Status.DONE),
        ),
    )
    budget_used = None
    if project.budget_hours:
        budget_used = int(hours["hours"] * 100 / project.budget_hours)
    unbilled_value = None
    if project.hourly_rate is not None:
        unbilled_value = (hours["unbilled"] * project.hourly_rate).quantize(Decimal("0.01"))
    return {
        **hours,
        "tasks": tasks["total"],
        "done": tasks["done"],
        "overdue": tasks["overdue"],
        "progress": int(tasks["done"] * 100 / tasks["total"]) if tasks["total"] else 0,
        "budget_used": budget_used,
        "unbilled_value": unbilled_value,
    }


def save_project(project: Project) -> Project:
    _check(project)
    project.save()
    return project


def delete_project(project: Project) -> None:
    """Delete a project with no time logged. Otherwise mark it cancelled or
    done instead, so the hours stay on record."""
    if project.time_entries.exists():
        raise ProjectError(
            f"{project} has time logged, so it can't be deleted. Mark it done or cancelled instead."
        )
    project.delete()


# --- tasks --------------------------------------------------------------------


def tasks(*, project=None, assignee=None, status: str = "", query: str = "") -> QuerySet:
    found = Task.objects.select_related("project", "assignee")
    if project is not None:
        found = found.filter(project=project)
    if assignee is not None:
        found = found.filter(assignee=assignee)
    if status in Task.Status.values:
        found = found.filter(status=status)
    elif status == "open":
        found = found.exclude(status=Task.Status.DONE)
    query = query.strip()
    if query:
        found = found.filter(Q(title__icontains=query) | Q(project__name__icontains=query))
    return found


def board(*, project=None, assignee=None) -> list[dict]:
    """Columns for the task board, one per status. Done tasks show for 14
    days, so the column doesn't grow for ever."""
    found = tasks(project=project, assignee=assignee)
    if project is None:
        found = found.filter(project__status__in=[Project.Status.PLANNED, Project.Status.ACTIVE])
    since = timezone.now() - timedelta(days=14)
    shown = found.exclude(status=Task.Status.DONE) | found.filter(
        status=Task.Status.DONE, completed_at__gte=since
    )
    by_status = {}
    for task in shown:  # every column in one query
        by_status.setdefault(task.status, []).append(task)
    return [
        {"status": value, "label": label, "tasks": by_status.get(value, [])}
        for value, label in Task.Status.choices
    ]


def save_task(task: Task) -> Task:
    if task.status == Task.Status.DONE and task.completed_at is None:
        task.completed_at = timezone.now()
    elif task.status != Task.Status.DONE:
        task.completed_at = None
    if task._state.adding and not task.position:
        last = Task.objects.filter(project=task.project).order_by("-position").first()
        task.position = (last.position + 1) if last else 1
    _check(task)
    task.save()
    return task


def move_task(task: Task, status: str) -> Task:
    if status not in Task.Status.values:
        raise ProjectError("Unknown task status.")
    task.status = status
    return save_task(task)


def my_tasks(user, limit: int = 8) -> list[Task]:
    """Open tasks for a person, the ones due soonest first."""
    return list(
        tasks(assignee=user, status="open")
        .filter(project__status=Project.Status.ACTIVE)
        .order_by("due_date", "position")[:limit]
    )


# --- time ---------------------------------------------------------------------


def log_time(*, user, project, hours, date=None, task=None, note="", billable=True) -> TimeEntry:
    entry = TimeEntry(
        user=user,
        project=project,
        task=task,
        hours=_hours(hours),
        date=date or timezone.localdate(),
        note=note,
        billable=billable,
    )
    _check_entry(entry)
    entry.save()
    return entry


def _check_entry(entry: TimeEntry) -> None:
    if entry.task_id and entry.task.project_id != entry.project_id:
        raise ProjectError("That task belongs to another project.")
    if not entry.is_running and entry.hours <= 0:
        raise ProjectError("Enter the hours worked.")
    _check(entry)


def update_entry(entry: TimeEntry) -> TimeEntry:
    if TimeEntry.objects.filter(pk=entry.pk, invoice_id__isnull=False).exists():
        raise ProjectError("This time is on an invoice, so it can't be changed.")
    entry.hours = _hours(entry.hours)
    _check_entry(entry)
    entry.save()
    return entry


def delete_entry(entry: TimeEntry) -> None:
    if entry.is_invoiced:
        raise ProjectError("This time is on an invoice, so it can't be deleted.")
    entry.delete()


def running_timer(user) -> TimeEntry | None:
    if user is None or not user.is_authenticated:
        return None
    return (
        TimeEntry.objects.select_related("project", "task")
        .filter(user=user, started_at__isnull=False)
        .first()
    )


def start_timer(*, user, project, task=None, note="", billable=True) -> TimeEntry:
    """Start timing work on a project. Only one timer runs per person."""
    if running_timer(user):
        raise ProjectError("A timer is already running. Stop it first.")
    if not project.is_open:
        raise ProjectError(f"{project} is closed.")
    now = timezone.now()
    entry = TimeEntry(
        user=user,
        project=project,
        task=task,
        note=note,
        billable=billable,
        started_at=now,
        date=timezone.localdate(now),
    )
    _check_entry(entry)
    try:
        with transaction.atomic():
            entry.save()
    except IntegrityError as error:  # two starts at once
        raise ProjectError("A timer is already running. Stop it first.") from error
    return entry


def stop_timer(user) -> TimeEntry:
    """Stop the running timer and record the time, rounded up to the minute.
    A timer left running past midnight is capped at 24 hours."""
    entry = running_timer(user)
    if entry is None:
        raise ProjectError("No timer is running.")
    seconds = (timezone.now() - entry.started_at).total_seconds()
    minutes = max(1, int((seconds + 59) // 60))
    entry.hours = min(_hours(Decimal(minutes) / 60), Decimal("24"))
    entry.started_at = None
    entry.save()
    return entry


def time_entries(*, user=None, project=None, start=None, end=None) -> QuerySet:
    found = TimeEntry.objects.select_related("project", "task", "user").filter(
        started_at__isnull=True
    )
    if user is not None:
        found = found.filter(user=user)
    if project is not None:
        found = found.filter(project=project)
    if start:
        found = found.filter(date__gte=start)
    if end:
        found = found.filter(date__lte=end)
    return found


def week_start(day=None):
    day = day or timezone.localdate()
    return day - timedelta(days=day.weekday())


def timesheet(user, start) -> dict:
    """A week for one person: a row per project with hours per day."""
    days = [start + timedelta(days=i) for i in range(7)]
    entries = time_entries(user=user, start=days[0], end=days[-1])
    grid = defaultdict(lambda: defaultdict(lambda: ZERO))
    projects_seen = {}
    for entry in entries:
        projects_seen[entry.project_id] = entry.project
        grid[entry.project_id][entry.date] += entry.hours
    rows = []
    for project_id, project in sorted(projects_seen.items(), key=lambda item: str(item[1])):
        hours = [grid[project_id][day] for day in days]
        rows.append({"project": project, "hours": hours, "total": sum(hours, ZERO)})
    totals = [sum((row["hours"][i] for row in rows), ZERO) for i in range(7)]
    return {
        "days": days,
        "rows": rows,
        "totals": totals,
        "total": sum(totals, ZERO),
        "entries": list(entries),
    }


def hours_this_week(user) -> Decimal:
    start = week_start()
    total = time_entries(user=user, start=start).aggregate(total=Sum("hours"))["total"]
    return _hours(total)


def dashboard(user) -> dict:
    today = timezone.localdate()
    counts = Project.objects.filter(status=Project.Status.ACTIVE).aggregate(
        active=Count("pk"), late=Count("pk", filter=Q(due_date__lt=today))
    )
    hours = TimeEntry.objects.filter(started_at__isnull=True).aggregate(
        week=Sum("hours", filter=Q(user=user, date__gte=week_start())),
        unbilled=Sum("hours", filter=Q(billable=True, invoice_id__isnull=True)),
    )
    return {
        **counts,
        "hours_week": _hours(hours["week"]),
        "unbilled": _hours(hours["unbilled"]),
        "my_tasks": my_tasks(user),
        "timer": running_timer(user),
    }


# --- billable time → invoice ---------------------------------------------------


def orders_on() -> bool:
    return modules.is_enabled("orders")


def unbilled(project: Project) -> QuerySet:
    return time_entries(project=project).filter(billable=True, invoice_id__isnull=True)


def invoice_lines(project: Project, entries) -> list[dict]:
    """One invoice line per task (and one for time not on a task), at the
    project's hourly rate."""
    if project.hourly_rate is None:
        raise ProjectError("Set an hourly rate on the project first.")
    by_task = defaultdict(lambda: ZERO)
    titles = {}
    for entry in entries:
        key = entry.task_id
        by_task[key] += entry.hours
        titles[key] = entry.task.title if entry.task_id else ""
    lines = []
    for key in sorted(by_task, key=lambda k: (k is None, titles[k].lower())):
        title = titles[key]
        description = f"{project.name}: {title}" if title else f"{project.name}: other work"
        lines.append(
            {
                "description": description[:255],
                "quantity": by_task[key],
                "unit": "hour",
                "unit_price": project.hourly_rate,
            }
        )
    return lines


@transaction.atomic
def invoice_time(project: Project, *, user=None) -> dict:
    """Put the project's unbilled billable hours on a new draft invoice for its
    customer, and mark those hours as invoiced. Needs Orders."""
    if not orders_on():
        raise ProjectError("Switch on Orders to invoice time.")
    if project.contact_id is None:
        raise ProjectError("Choose the customer on the project first.")
    entries = list(unbilled(project).select_for_update(of=("self",)))
    if not entries:
        raise ProjectError("There are no unbilled hours on this project.")
    from modules.orders import services as orders

    try:
        invoice = orders.create_invoice(
            project.contact_id,
            invoice_lines(project, entries),
            user=user,
            reference=project.code or project.name[:60],
        )
    except orders.OrderError as error:
        raise ProjectError(str(error)) from error
    made = orders.summary(invoice.pk)
    for entry in entries:  # one by one, so each change is in the audit log
        entry.invoice_id = invoice.pk
        entry.invoice_label = made["label"]
        entry.save(update_fields=["invoice_id", "invoice_label", "updated_at"])
    return made


def hours_report(start, end) -> list[dict]:
    """Hours logged per project from `start` up to, not including, `end`."""
    rows = (
        time_entries(start=start, end=end - timedelta(days=1))
        .values("project__name")
        .annotate(
            total=Sum("hours"),
            billable_total=Sum("hours", filter=Q(billable=True)),
        )
        .order_by("-total")
    )
    return [
        {
            "project": row["project__name"],
            "hours": _hours(row["total"]),
            "billable": _hours(row["billable_total"]),
        }
        for row in rows
    ]
