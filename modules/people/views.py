from django.contrib import messages
from django.contrib.auth.decorators import permission_required
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from core.exports import csv_response
from modules.people import services
from modules.people.forms import DepartmentForm, DocumentForm, EmployeeForm
from modules.people.models import Department, Document, Employee

VIEW = services.VIEW
MANAGE = services.MANAGE


@permission_required(VIEW, raise_exception=True)
@require_safe
def directory(request):
    former = request.GET.get("former") == "1" and request.user.has_perm(MANAGE)
    department = None
    if request.GET.get("department"):
        department = Department.objects.filter(pk=request.GET["department"]).first()
    found = services.employees(query=request.GET.get("q", ""), department=department, former=former)
    return render(
        request,
        "people/directory.html",
        {
            "employees": found,
            "q": request.GET.get("q", ""),
            "department": department,
            "departments": services.departments(),
            "former": former,
            "today": timezone.localdate(),
            "summary": services.summary() if request.user.has_perm(MANAGE) else None,
            "expiring": services.expiring_documents()[:10] if request.user.has_perm(MANAGE) else [],
        },
    )


@permission_required(VIEW, raise_exception=True)
@require_safe
def me(request):
    mine = services.employee_for(request.user)
    if mine is None:
        messages.info(request, "Your account isn't linked to a staff record yet. Ask a Manager.")
        return redirect("people:index")
    return redirect(mine)


def _employee(request, pk) -> Employee:
    """An employee the user may look at: former staff only for Managers."""
    employee = services.get_employee(pk, private=request.user.has_perm(MANAGE))
    if employee is None:
        raise Http404
    if not employee.is_current() and not services.can_see_private(request.user, employee):
        raise Http404
    return employee


@permission_required(VIEW, raise_exception=True)
@require_safe
def employee_detail(request, pk):
    request.menu_path = "/people/"
    employee = _employee(request, pk)
    private = services.can_see_private(request.user, employee)
    if private:
        services.load_private(employee, request.user)
    return render(
        request,
        "people/employee.html",
        {
            "employee": employee,
            "private": private,
            "is_me": employee.user_id is not None and employee.user_id == request.user.pk,
            "reports": services.employees().filter(manager=employee),
            "documents": employee.documents.all() if private else [],
            "document_form": DocumentForm() if request.user.has_perm(MANAGE) else None,
        },
    )


@permission_required(MANAGE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def employee_edit(request, pk=None):
    employee = get_object_or_404(Employee, pk=pk) if pk else None
    form = EmployeeForm(request.POST or None, instance=employee)
    if request.method == "POST" and form.is_valid():
        try:
            saved = services.save_employee(form.save())
        except services.PeopleError as error:
            form.add_error("manager", str(error))
        else:
            messages.success(request, f"Saved {saved.name}.")
            return redirect(saved)
    return render(request, "people/form.html", {"form": form, "employee": employee})


@permission_required(MANAGE, raise_exception=True)
@require_POST
def employee_delete(request, pk):
    employee = get_object_or_404(Employee, pk=pk)
    for document in list(employee.documents.all()):
        services.delete_document(document)
    employee.delete()
    messages.success(request, f"Deleted {employee.name}'s record.")
    return redirect("people:index")


@permission_required(MANAGE, raise_exception=True)
@require_safe
def export(request):
    columns = [
        "Name",
        "Job title",
        "Department",
        "Reports to",
        "Work email",
        "Work phone",
        "Employment",
        "Started on",
        "Left on",
    ]
    rows = [
        [
            e.name,
            e.job_title,
            e.department.name if e.department else "",
            e.manager.name if e.manager else "",
            e.work_email,
            e.work_phone,
            e.get_employment_display(),
            e.starts_on.isoformat() if e.starts_on else "",
            e.ends_on.isoformat() if e.ends_on else "",
        ]
        for e in Employee.objects.select_related("department", "manager")
    ]
    return csv_response(f"staff-{timezone.localdate().isoformat()}.csv", columns, rows)


# --- documents --------------------------------------------------------------------


@permission_required(MANAGE, raise_exception=True)
@require_POST
def document_add(request, pk):
    employee = get_object_or_404(Employee, pk=pk)
    form = DocumentForm(request.POST, request.FILES)
    if form.is_valid():
        document = form.save(commit=False)
        document.employee = employee
        document.save()
        messages.success(request, f"Added “{document.title}”.")
    else:
        for errors in form.errors.values():
            for error in errors:
                messages.error(request, error)
    return redirect(employee)


@permission_required(VIEW, raise_exception=True)
@require_safe
def document_file(request, pk):
    """The file, only for Managers and the person it belongs to."""
    document = get_object_or_404(
        services.public(Document.objects.select_related("employee"), "employee"), pk=pk
    )
    if not services.can_see_private(request.user, document.employee):
        raise Http404
    response = FileResponse(document.file.open("rb"))
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "private, no-store"
    return response


@permission_required(MANAGE, raise_exception=True)
@require_POST
def document_delete(request, pk):
    document = get_object_or_404(Document.objects.select_related("employee"), pk=pk)
    services.delete_document(document)
    messages.success(request, f"Deleted “{document.title}”.")
    return redirect(document.employee)


# --- departments ------------------------------------------------------------------


@permission_required(MANAGE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def departments(request):
    form = DepartmentForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, f"Added {form.instance.name}.")
        return redirect("people:departments")
    found = services.departments()
    counts = {d.pk: services.employees(department=d).count() for d in found}
    return render(
        request,
        "people/departments.html",
        {"form": form, "departments": [(d, counts[d.pk]) for d in found]},
    )


@permission_required(MANAGE, raise_exception=True)
@require_POST
def department_delete(request, pk):
    department = get_object_or_404(Department, pk=pk)
    department.delete()  # its staff stay, with no department
    messages.success(request, f"Deleted {department.name}.")
    return redirect("people:departments")
