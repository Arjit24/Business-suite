"""People: what views and other modules (Leave) call. Never import
`modules.people.models` from another module; use these."""

from datetime import date, timedelta

from django.db import transaction
from django.db.models import Count, Q, QuerySet
from django.utils import timezone

from core.request_cache import cached
from core.uploads import check_photo_or_pdf
from modules.people import hr
from modules.people.models import Department, Document, Employee

VIEW = "people.view_directory"
MANAGE = "people.manage_people"


class PeopleError(ValueError):
    """Something can't be done; the message says why, in plain words."""


def private_details(employee: Employee, user) -> dict | None:
    """The private details for someone allowed to see them (`can_see_private`):
    a dict of PRIVATE_FIELDS (notes only for `manage_people`), or None when
    they're locked to this person (`hr.why_locked` says why)."""
    notes = user.has_perm(MANAGE)
    values = hr.read(employee, notes=notes)
    if values is not None and not notes:
        values["notes"] = ""
    return values


def load_private(employee: Employee, user) -> Employee:
    """Put the private details on the employee as attributes, for templates;
    `employee.private_locked` is True when they're locked to this person."""
    values = private_details(employee, user)
    employee.private_locked = values is None
    for name, value in (values or {}).items():
        setattr(employee, name, value)
    return employee


def private_for_form(employee: Employee | None, user) -> dict | None:
    """What the edit form starts with: as `private_details`, blanks for a new
    employee, None when locked to this person."""
    if employee is not None:
        return private_details(employee, user)
    return None if hr.exists() and hr.hr_key() is None else hr.blank()


def save_private(employee: Employee, values: dict) -> None:
    """Save private details (`manage_people`), encrypted. PeopleError when
    they're locked to this person."""
    try:
        hr.write(employee, values)
    except hr.Locked as error:
        raise PeopleError(str(error)) from error


def employees(*, query: str = "", department=None, former: bool = False, day=None) -> QuerySet:
    """Current employees (or, with former=True, those who have left), by name."""
    day = day or timezone.localdate()
    found = Employee.objects.select_related("department", "manager", "user")
    found = (
        found.filter(ends_on__lt=day)
        if former
        else found.filter(Q(ends_on__isnull=True) | Q(ends_on__gte=day))
    )
    query = query.strip()
    if query:
        found = found.filter(
            Q(name__icontains=query)
            | Q(job_title__icontains=query)
            | Q(work_email__icontains=query)
            | Q(work_phone__icontains=query)
            | Q(department__name__icontains=query)
        )
    if department is not None:
        found = found.filter(department=department)
    return found


def get_employee(employee_id) -> Employee | None:
    """One employee (their private details through `private_details`)."""
    try:
        return Employee.objects.select_related("department", "manager", "user").get(pk=employee_id)
    except (Employee.DoesNotExist, ValueError, TypeError):
        return None


def employee_for(user) -> Employee | None:
    """The employee record linked to a sign-in account, if any."""
    if user is None or not user.is_authenticated:
        return None
    # Asked for several times on most Leave pages: read it once per request.
    return cached(f"employee_for:{user.pk}", Employee.objects.filter(user=user).first)


def names(ids) -> dict:
    """{employee id: name} for the ids given."""
    return dict(Employee.objects.filter(pk__in=list(ids)).values_list("pk", "name"))


def manager_user(employee_id):
    """The sign-in account of the person this employee reports to, if any."""
    employee = Employee.objects.select_related("manager__user").filter(pk=employee_id).first()
    if employee is None or employee.manager is None:
        return None
    return employee.manager.user


def report_ids(user) -> list:
    """Ids of the employees who report directly to this user's employee record."""
    me = employee_for(user)
    if me is None:
        return []
    reports = Employee.objects.filter(manager=me).values_list("pk", flat=True)
    return list(cached(f"report_ids:{me.pk}", lambda: list(reports)))


def can_see_private(user, employee: Employee) -> bool:
    return user.has_perm(MANAGE) or (employee.user_id is not None and employee.user_id == user.pk)


def departments() -> QuerySet:
    return Department.objects.all()


def save_employee(employee: Employee) -> Employee:
    if employee.manager_id:
        # Walk up the chain so nobody ends up (indirectly) reporting to themselves.
        seen, boss = {employee.pk}, employee.manager
        while boss is not None:
            if boss.pk in seen:
                raise PeopleError("That would make a loop: they'd end up reporting to themselves.")
            seen.add(boss.pk)
            boss = boss.manager
    employee.full_clean()
    employee.save()
    return employee


def check_document(upload) -> None:
    check_photo_or_pdf(upload, what="The document")


def add_document(document: Document, upload) -> Document:
    """Save a new document; its file is encrypted. PeopleError when private
    details are locked to this person."""
    try:
        return hr.add_document(document, upload)
    except hr.Locked as error:
        raise PeopleError(str(error)) from error


def document_bytes(document: Document) -> bytes | None:
    """The document's file, or None when it's locked to this person."""
    return hr.document_bytes(document)


def delete_document(document: Document) -> None:
    with transaction.atomic():
        document.delete()
    document.file.delete(save=False)


def expiring_documents(days: int = 30, *, day: date | None = None) -> QuerySet:
    """Documents of current staff that run out within `days` (or already have)."""
    day = day or timezone.localdate()
    return (
        Document.objects.select_related("employee")
        .filter(expires_on__isnull=False, expires_on__lte=day + timedelta(days=days))
        .filter(Q(employee__ends_on__isnull=True) | Q(employee__ends_on__gte=day))
        .order_by("expires_on")
    )


def summary(*, day: date | None = None) -> dict:
    day = day or timezone.localdate()
    current = Q(ends_on__isnull=True) | Q(ends_on__gte=day)
    counts = Employee.objects.aggregate(
        headcount=Count("pk", filter=current),
        joined_this_year=Count("pk", filter=current & Q(starts_on__year=day.year)),
        starting_soon=Count("pk", filter=Q(starts_on__gt=day)),
    )
    return {**counts, "expiring": expiring_documents(day=day).count()}
