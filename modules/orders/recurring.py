"""Recurring invoices: copies of an invoice made on a schedule (the daily
job), kept as drafts, issued, or issued and emailed."""

import calendar
from datetime import date, timedelta

from django.db import transaction
from django.utils import timezone

from modules.orders.models import Document, Kind, RecurringInvoice, Status

MAX_PER_RUN = 24  # catching up after a long break: at most this many copies per schedule


class RecurringError(ValueError):
    """The schedule can't be saved or run; the message says why."""


def occurrence(schedule: RecurringInvoice, n: int) -> date:
    """The date of copy number n (0 = the first)."""
    start, step = schedule.starts_on, schedule.interval * n
    if schedule.every == RecurringInvoice.Every.WEEK:
        return start + timedelta(weeks=step)
    months = step * {"month": 1, "quarter": 3, "year": 12}[schedule.every]
    index = start.year * 12 + start.month - 1 + months
    year, month = index // 12, index % 12 + 1
    return date(year, month, min(start.day, calendar.monthrange(year, month)[1]))


def save_schedule(schedule: RecurringInvoice) -> RecurringInvoice:
    if schedule.template.kind != Kind.INVOICE:
        raise RecurringError("Only invoices can repeat.")
    if schedule.template.status in (Status.VOID, Status.CANCELLED):
        raise RecurringError("A void invoice can't be repeated.")
    if not 1 <= schedule.interval <= 52:
        raise RecurringError("Repeat every 1 to 52 periods.")
    if schedule.ends_on and schedule.ends_on < schedule.starts_on:
        raise RecurringError("It ends before it starts.")
    schedule.next_on = occurrence(schedule, schedule.made)
    schedule.save()
    return schedule


def _copy(schedule: RecurringInvoice, on: date) -> Document:
    from modules.orders import services

    template = schedule.template
    due = None
    if template.due_date:
        due = on + (template.due_date - template.issue_date)
    return services.create_document(
        Kind.INVOICE,
        contact=template.contact,
        lines=[
            {name: getattr(line, name) for name in services.LINE_FIELDS}
            for line in template.lines.all()
        ],
        taxes=list(template.taxes.all()),
        issue_date=on,
        due_date=due,
        reference=template.reference,
        terms=template.terms,
        notes=template.notes,
    )


def make_due(schedule: RecurringInvoice, today: date | None = None) -> list[Document]:
    """Make every copy due on or before today. Stops at the end date, and
    after MAX_PER_RUN copies so a schedule left off for years can't flood."""
    from modules.orders import emails, services

    today = today or timezone.localdate()
    made = []
    while (
        schedule.is_active
        and schedule.next_on <= today
        and (schedule.ends_on is None or schedule.next_on <= schedule.ends_on)
        and len(made) < MAX_PER_RUN
    ):
        with transaction.atomic():
            document = _copy(schedule, schedule.next_on)
            if schedule.then in (RecurringInvoice.Then.ISSUE, RecurringInvoice.Then.EMAIL):
                document = services.issue(document)
            schedule.made += 1
            schedule.last_document = document
            schedule.next_on = occurrence(schedule, schedule.made)
            schedule.last_error = ""
            schedule.save()
        made.append(document)
        if schedule.then == RecurringInvoice.Then.EMAIL:
            start = emails.defaults(document)
            try:
                emails.send_document(document, **start)
            except emails.EmailError as error:
                schedule.last_error = f"{document.number} wasn't emailed: {error}"[:255]
                schedule.save(update_fields=["last_error", "updated_at"])
    if schedule.ends_on and schedule.next_on > schedule.ends_on and schedule.is_active:
        schedule.is_active = False  # finished
        schedule.save(update_fields=["is_active", "updated_at"])
    return made


def run(today: date | None = None) -> list[str]:
    """The daily job: make what's due for every running schedule."""
    today = today or timezone.localdate()
    done = []
    for schedule in RecurringInvoice.objects.filter(is_active=True, next_on__lte=today):
        try:
            made = make_due(schedule, today)
        except Exception as error:  # noqa: BLE001 (one bad schedule mustn't stop the others)
            schedule.last_error = str(error)[:255]
            schedule.save(update_fields=["last_error", "updated_at"])
            done.append(f"Recurring invoice for {schedule.template.contact_name} failed: {error}")
            continue
        for document in made:
            done.append(f"Made {document} for {document.contact_name}")
    return done
