from datetime import date, timedelta

from django.contrib import messages
from django.contrib.auth.decorators import permission_required
from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from modules.projects import services
from modules.projects.forms import ProjectForm, TaskForm, TimeEntryForm, TimerForm
from modules.projects.models import Project, Task, TimeEntry

VIEW = "projects.view_projects"
TASKS = "projects.manage_tasks"
TIME = "projects.log_time"
MANAGE = "projects.manage_projects"
INVOICE = "projects.invoice_time"
PAGE_SIZE = 50


def _back(request, fallback):
    target = request.POST.get("next") or request.GET.get("next")
    if target and url_has_allowed_host_and_scheme(target, {request.get_host()}):
        return redirect(target)
    return redirect(fallback)


# --- projects -----------------------------------------------------------------


@permission_required(VIEW, raise_exception=True)
@require_safe
def project_list(request):
    status = request.GET.get("status", "open")
    q = request.GET.get("q", "")
    found = list(services.projects(q, status=status))
    hours = services.hours_by_project(p.pk for p in found)
    rows = [
        {
            "project": p,
            "hours": hours.get(p.pk, {}).get("hours", 0),
            "progress": int(p.done_count * 100 / p.task_count) if p.task_count else 0,
        }
        for p in found
    ]
    return render(
        request,
        "projects/list.html",
        {
            "rows": rows,
            "q": q,
            "status": status,
            "statuses": [("open", "Open"), *Project.Status.choices, ("all", "All")],
        },
    )


@permission_required(VIEW, raise_exception=True)
@require_safe
def project_detail(request, pk):
    project = get_object_or_404(Project.objects.select_related("contact", "owner"), pk=pk)
    return render(
        request,
        "projects/project.html",
        {
            "project": project,
            "summary": services.summary(project),
            "columns": services.board(project=project),
            "statuses": Task.Status.choices,
            "entries": services.time_entries(project=project)[:15],
            "orders_on": services.orders_on(),
            "timer": services.running_timer(request.user),
        },
    )


@permission_required(MANAGE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def project_edit(request, pk=None):
    project = get_object_or_404(Project, pk=pk) if pk else None
    initial = {} if project else {"owner": request.user.pk}
    if not project and request.GET.get("contact"):
        initial["contact"] = request.GET["contact"]
    form = ProjectForm(request.POST or None, instance=project, initial=initial)
    if request.method == "POST" and form.is_valid():
        try:
            saved = services.save_project(form.save(commit=False))
        except services.ProjectError as error:
            form.add_error(None, str(error))
        else:
            messages.success(request, f"Saved {saved}.")
            return redirect(saved)
    return render(request, "projects/project_form.html", {"form": form, "project": project})


@permission_required(MANAGE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def project_delete(request, pk):
    project = get_object_or_404(Project, pk=pk)
    if request.method == "POST":
        try:
            services.delete_project(project)
        except services.ProjectError as error:
            messages.error(request, str(error))
            return redirect(project)
        messages.success(request, f"Deleted {project}.")
        return redirect("projects:index")
    return render(
        request,
        "projects/confirm_delete.html",
        {"object": project, "has_time": project.time_entries.exists(), "back": project},
    )


@permission_required(INVOICE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def project_invoice(request, pk):
    project = get_object_or_404(Project.objects.select_related("contact"), pk=pk)
    entries = list(services.unbilled(project))
    lines, problem = [], ""
    try:
        if not services.orders_on():
            raise services.ProjectError("Switch on Orders to invoice time.")
        if project.contact_id is None:
            raise services.ProjectError("Choose the customer on the project first.")
        lines = services.invoice_lines(project, entries) if entries else []
    except services.ProjectError as error:
        problem = str(error)
    if request.method == "POST" and not problem:
        try:
            made = services.invoice_time(project, user=request.user)
        except services.ProjectError as error:
            messages.error(request, str(error))
        else:
            messages.success(request, f"{made['label']} made from the unbilled hours.")
            return redirect(made["url"])
    lines = [{**line, "amount": line["quantity"] * line["unit_price"]} for line in lines]
    total = sum((line["amount"] for line in lines), 0)
    return render(
        request,
        "projects/invoice.html",
        {
            "project": project,
            "entries": entries,
            "lines": lines,
            "total": total,
            "problem": problem,
        },
    )


# --- tasks --------------------------------------------------------------------


@permission_required(VIEW, raise_exception=True)
@require_safe
def task_board(request):
    project = None
    if request.GET.get("project"):
        project = Project.objects.filter(pk=request.GET["project"]).first()
    mine = request.GET.get("mine") == "1"
    context = {
        "columns": services.board(project=project, assignee=request.user if mine else None),
        "statuses": Task.Status.choices,
        "project": project,
        "projects": services.projects(),
        "mine": mine,
    }
    if request.headers.get("HX-Request"):
        return render(request, "projects/_board.html", context)
    return render(request, "projects/board.html", context)


@permission_required(VIEW, raise_exception=True)
@require_safe
def my_tasks(request):
    show = request.GET.get("show", "open")
    found = services.tasks(assignee=request.user, status="open" if show == "open" else "")
    page = Paginator(found.order_by("due_date", "position"), PAGE_SIZE).get_page(
        request.GET.get("page")
    )
    return render(request, "projects/my_tasks.html", {"page": page, "show": show})


@permission_required(TASKS, raise_exception=True)
@require_http_methods(["GET", "POST"])
def task_edit(request, pk=None):
    task = get_object_or_404(Task.objects.select_related("project"), pk=pk) if pk else None
    initial = {}
    if task is None:
        initial = {"project": request.GET.get("project"), "status": request.GET.get("status")}
        initial = {key: value for key, value in initial.items() if value}
    form = TaskForm(request.POST or None, instance=task, initial=initial)
    if request.method == "POST" and form.is_valid():
        try:
            saved = services.save_task(form.save(commit=False))
        except services.ProjectError as error:
            form.add_error(None, str(error))
        else:
            messages.success(request, f"Saved the task “{saved}”.")
            return _back(request, saved.project)
    return render(request, "projects/task_form.html", {"form": form, "task": task})


@permission_required(VIEW, raise_exception=True)
@require_safe
def task_detail(request, pk):
    task = get_object_or_404(Task.objects.select_related("project", "assignee"), pk=pk)
    request.menu_path = reverse("projects:board")
    entries = task.time_entries.filter(started_at__isnull=True).select_related("user")
    return render(
        request,
        "projects/task.html",
        {
            "task": task,
            "entries": entries,
            "logged": sum((e.hours for e in entries), 0),
            "statuses": Task.Status.choices,
        },
    )


@permission_required(TASKS, raise_exception=True)
@require_POST
def task_move(request, pk):
    task = get_object_or_404(Task, pk=pk)
    try:
        services.move_task(task, request.POST.get("status", ""))
    except services.ProjectError as error:
        messages.error(request, str(error))
    if request.headers.get("HX-Request"):
        return task_board(_as_get(request))
    return _back(request, "projects:board")


def _as_get(request):
    """Re-render the board after an HTMX move, with the board's own filters."""
    request.method = "GET"
    request.GET = request.POST.copy()
    return request


@permission_required(MANAGE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def task_delete(request, pk):
    task = get_object_or_404(Task.objects.select_related("project"), pk=pk)
    if request.method == "POST":
        project = task.project
        task.delete()
        messages.success(request, f"Deleted the task “{task}”.")
        return redirect(project)
    return render(
        request,
        "projects/confirm_delete.html",
        {"object": task, "has_time": False, "back": task},
    )


# --- time ---------------------------------------------------------------------


def _week(request):
    try:
        start = date.fromisoformat(request.GET.get("week", ""))
    except ValueError:
        start = None
    return services.week_start(start)


@permission_required(TIME, raise_exception=True)
@require_safe
def timesheet(request):
    start = _week(request)
    return render(
        request,
        "projects/timesheet.html",
        {
            "sheet": services.timesheet(request.user, start),
            "start": start,
            "previous": start - timedelta(days=7),
            "next": start + timedelta(days=7),
            "this_week": services.week_start(),
            "timer": services.running_timer(request.user),
            "timer_form": TimerForm(),
        },
    )


def _own_entry(request, pk):
    entry = get_object_or_404(TimeEntry.objects.select_related("project", "task"), pk=pk)
    if entry.user_id != request.user.pk and not request.user.has_perm(MANAGE):
        raise Http404
    return entry


@permission_required(TIME, raise_exception=True)
@require_http_methods(["GET", "POST"])
def time_edit(request, pk=None):
    entry = _own_entry(request, pk) if pk else None
    if entry and entry.is_invoiced:
        messages.error(request, "This time is on an invoice, so it can't be changed.")
        return redirect("projects:timesheet")
    initial = {}
    if entry is None:
        initial = {key: request.GET.get(key) for key in ("project", "task", "date")}
        initial = {key: value for key, value in initial.items() if value}
    form = TimeEntryForm(request.POST or None, instance=entry, initial=initial)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            if entry is None:
                services.log_time(user=request.user, **data)
            else:
                services.update_entry(form.save(commit=False))
        except services.ProjectError as error:
            form.add_error(None, str(error))
        else:
            messages.success(request, f"{data['hours']} h logged on {data['project']}.")
            return _back(
                request, f"{reverse('projects:timesheet')}?week={services.week_start(data['date'])}"
            )
    return render(request, "projects/time_form.html", {"form": form, "entry": entry})


@permission_required(TIME, raise_exception=True)
@require_POST
def time_delete(request, pk):
    entry = _own_entry(request, pk)
    try:
        services.delete_entry(entry)
    except services.ProjectError as error:
        messages.error(request, str(error))
    else:
        messages.success(request, "Time entry deleted.")
    return _back(request, "projects:timesheet")


@permission_required(TIME, raise_exception=True)
@require_POST
def timer_start(request):
    form = TimerForm(request.POST)
    if form.is_valid():
        try:
            services.start_timer(user=request.user, **form.cleaned_data)
        except services.ProjectError as error:
            messages.error(request, str(error))
        else:
            messages.success(request, f"Timer started on {form.cleaned_data['project']}.")
    else:
        messages.error(request, " ".join(e for errors in form.errors.values() for e in errors))
    return _back(request, "projects:timesheet")


@permission_required(TIME, raise_exception=True)
@require_POST
def timer_stop(request):
    try:
        entry = services.stop_timer(request.user)
    except services.ProjectError as error:
        messages.error(request, str(error))
    else:
        messages.success(request, f"Stopped: {entry.hours} h logged on {entry.project}.")
    return _back(request, "projects:timesheet")
