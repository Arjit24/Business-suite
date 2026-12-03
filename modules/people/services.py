"""People: what views and other modules (Leave) call. Never import
`modules.people.models` from another module; use these."""

from datetime import date, timedelta

from django.db import connection, transaction
from django.db.models import Count, Q, QuerySet
from django.utils import timezone

from core.request_cache import cached
from core.uploads import check_photo_or_pdf
from modules.people.models import PRIVATE_FIELDS, Department, Document, Employee

VIEW = "people.view_directory"
MANAGE = "people.manage_people"


class PeopleError(ValueError):
    """Something can't be done; the message says why, in plain words."""


def public(found: QuerySet, *related: str, own: bool = True) -> QuerySet:
    """Leave out the private details (of the employees, unless `own` is
    False, and of the related employees named, e.g. "manager"): in team mode
    only `manage_people` may read them, so they're loaded only where shown
    (`load_private`)."""
    mine = [""] if own and found.model is Employee else []
    paths = mine + [f"{r}__" for r in related]
    return found.defer(*(f"{path}{name}" for path in paths for name in PRIVATE_FIELDS))


def load_private(employee: Employee, user) -> Employee:
    """Fill in the private details for someone allowed to see them
    (`can_see_private`). The person themselves reads their own through the
    database function `people_private` in team mode (people.db_access), and
    never sees the Managers' notes."""
    if not employee.get_deferred_fields() & set(PRIVATE_FIELDS):
        values = {name: getattr(employee, name) for name in PRIVATE_FIELDS}  # loaded already
    elif user.has_perm(MANAGE) or not getattr(connection, "as_person", False):
        values = Employee.objects.filter(pk=employee.pk).values(*PRIVATE_FIELDS).first() or {}
    else:
        own = [name for name in PRIVATE_FIELDS if name != "notes"]
        with connection.cursor() as cursor:
            columns = ", ".join(own)  # names from PRIVATE_FIELDS
            cursor.execute(f"SELECT {columns} FROM people_private(%s)", [employee.pk])  # noqa: S608
            row = cursor.fetchone()
        values = dict(zip(own, row, strict=True)) if row else {}
    for name in PRIVATE_FIELDS:
        value = values.get(name)
        setattr(employee, name, "" if value is None and name != "birthday" else value)
    if not user.has_perm(MANAGE):
        employee.notes = ""
    return employee


def employees(*, query: str = "", department=None, former: bool = False, day=None) -> QuerySet:
    """Current employees (or, with former=True, those who have left), by name."""
    day = day or timezone.localdate()
    found = public(Employee.objects.select_related("department", "manager", "user"), "manager")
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


def get_employee(employee_id, *, private: bool = False) -> Employee | None:
    """One employee; with `private`, their private details too (only for
    those with `manage_people`)."""
    try:
        return public(
            Employee.objects.select_related("department", "manager", "user"),
            "manager",
            own=not private,
        ).get(pk=employee_id)
    except (Employee.DoesNotExist, ValueError, TypeError):
        return None


def employee_for(user) -> Employee | None:
    """The employee record linked to a sign-in account, if any."""
    if user is None or not user.is_authenticated:
        return None
    # Asked for several times on most Leave pages: read it once per request.
    return cached(f"employee_for:{user.pk}", public(Employee.objects.filter(user=user)).first)


def names(ids) -> dict:
    """{employee id: name} for the ids given."""
    return dict(Employee.objects.filter(pk__in=list(ids)).values_list("pk", "name"))


def manager_user(employee_id):
    """The sign-in account of the person this employee reports to, if any."""
    employee = (
        public(Employee.objects.select_related("manager__user"), "manager")
        .filter(pk=employee_id)
        .first()
    )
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
