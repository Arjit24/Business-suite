"""Appointments: what views, the dashboard and other code call.

Free times come from the opening hours, less time off and the appointments
already booked. Up to `capacity` appointments may overlap. Contacts are reached
through `contacts.services`; an appointment goes on an invoice through
`orders.services`, only when Orders is on.
"""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.db import transaction
from django.db.models import Count, Q, QuerySet
from django.utils import timezone

from contacts import services as contacts
from core import modules
from core.models import BusinessProfile
from modules.appointments.models import (
    Appointment,
    BookingSettings,
    OpeningHours,
    Service,
    TimeOff,
)

Status = Appointment.Status


class AppointmentError(ValueError):
    """Something can't be done; the message says why, in plain words."""


# --- time -------------------------------------------------------------------


def business_tz() -> ZoneInfo:
    try:
        profile = BusinessProfile.current()  # read once per request
        return ZoneInfo((profile and profile.timezone) or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def today(tz=None) -> date:
    return timezone.localtime(timezone.now(), tz or business_tz()).date()


def at(day: date, moment: time, tz=None) -> datetime:
    """A wall-clock time on a day, in the business's timezone."""
    return datetime.combine(day, moment, tzinfo=tz or business_tz())


def day_bounds(day: date, tz=None) -> tuple[datetime, datetime]:
    tz = tz or business_tz()
    return at(day, time.min, tz), at(day + timedelta(days=1), time.min, tz)


def week_start(day: date) -> date:
    return day - timedelta(days=day.weekday())


# --- lookups ----------------------------------------------------------------


def booking_settings() -> BookingSettings:
    return BookingSettings.get()


def services(*, public_only: bool = False, active_only: bool = False) -> QuerySet:
    found = Service.objects.all()
    if active_only or public_only:
        found = found.filter(is_active=True)
    if public_only:
        found = found.filter(is_public=True)
    return found


def hours_by_weekday() -> dict[int, list[OpeningHours]]:
    found = {day: [] for day in range(7)}
    for row in OpeningHours.objects.all():
        found[row.weekday].append(row)
    return found


def time_off(start: date | None = None) -> QuerySet:
    found = TimeOff.objects.all()
    return found.filter(ends_on__gte=start) if start else found


def _off_on(day: date, off) -> bool:
    return any(row.starts_on <= day <= row.ends_on for row in off)


def appointments(*, start=None, end=None, status=None, staff=None) -> QuerySet:
    found = Appointment.objects.select_related("service", "contact", "staff")
    if start is not None:
        found = found.filter(starts_at__gte=start)
    if end is not None:
        found = found.filter(starts_at__lt=end)
    if status:
        found = found.filter(status__in=[status] if isinstance(status, str) else status)
    if staff is not None:
        found = found.filter(staff=staff)
    return found


def _busy(start: datetime, end: datetime, *, exclude=None) -> list[tuple[datetime, datetime]]:
    """What active appointments keep busy between start and end."""
    found = Appointment.objects.filter(
        status__in=Appointment.ACTIVE, starts_at__lt=end, busy_until__gt=start
    )
    if exclude is not None:
        found = found.exclude(pk=exclude)
    return list(found.values_list("starts_at", "busy_until"))


def _overlaps(start, until, busy) -> int:
    return sum(1 for b_start, b_until in busy if b_start < until and b_until > start)


# --- free times ---------------------------------------------------------------


class _Calendar:
    """Everything needed to work out free times over a stretch of days, read
    from the database once."""

    def __init__(self, service: Service, first: date, last: date, *, now=None):
        self.service = service
        self.cfg = booking_settings()
        self.tz = business_tz()
        self.now = now or timezone.now()
        self.hours = hours_by_weekday()
        self.off = list(time_off(first).filter(starts_on__lte=last))
        start, _ = day_bounds(first, self.tz)
        _, end = day_bounds(last, self.tz)
        self.busy = _busy(start - timedelta(hours=12), end + timedelta(hours=12))
        self.earliest = self.now + timedelta(hours=self.cfg.min_notice)
        self.last_day = today(self.tz) + timedelta(days=self.cfg.max_days_ahead)

    def slots(self, day: date) -> list[datetime]:
        if day > self.last_day or _off_on(day, self.off):
            return []
        length = timedelta(minutes=self.service.duration)
        keep = length + timedelta(minutes=self.service.buffer)
        step = timedelta(minutes=self.cfg.slot_step)
        found = []
        for row in self.hours[day.weekday()]:
            moment, closes = at(day, row.opens, self.tz), at(day, row.closes, self.tz)
            while moment + length <= closes:
                if (
                    moment >= self.earliest
                    and _overlaps(moment, moment + keep, self.busy) < self.cfg.capacity
                ):
                    found.append(moment)
                moment += step
        return sorted(set(found))


def free_slots(service: Service, day: date, *, now=None) -> list[datetime]:
    """Start times on `day` that customers can book for `service`."""
    return _Calendar(service, day, day, now=now).slots(day)


def free_days(service: Service, *, now=None, limit: int | None = None) -> dict[date, list]:
    """{day: [start times]} for every day from today with a free time, up to the
    furthest day bookings are taken (or `limit` days with times)."""
    tz = business_tz()
    first = today(tz)
    cfg = booking_settings()
    last = first + timedelta(days=cfg.max_days_ahead)
    calendar = _Calendar(service, first, last, now=now)
    found = {}
    day = first
    while day <= last and (limit is None or len(found) < limit):
        slots = calendar.slots(day)
        if slots:
            found[day] = slots
        day += timedelta(days=1)
    return found


def warnings_for(appointment: Appointment) -> list[str]:
    """Why a time staff chose may be a problem: nothing stops staff booking it."""
    if not appointment.is_active:
        return []
    tz = business_tz()
    found = []
    local_start = timezone.localtime(appointment.starts_at, tz)
    local_end = timezone.localtime(appointment.ends_at, tz)
    day = local_start.date()
    if _off_on(day, time_off(day).filter(starts_on__lte=day)):
        found.append("That day is marked as time off.")
    rows = hours_by_weekday()[day.weekday()]
    inside = any(
        at(day, r.opens, tz) <= local_start and local_end <= at(day, r.closes, tz) for r in rows
    )
    if not inside:
        found.append("It's outside the opening hours.")
    busy = _busy(appointment.starts_at, appointment.busy_until, exclude=appointment.pk)
    if (
        _overlaps(appointment.starts_at, appointment.busy_until, busy)
        >= booking_settings().capacity
    ):
        found.append("It overlaps other appointments at that time.")
    return found


# --- making and changing appointments ---------------------------------------


def contact_for(name: str, email: str, phone: str = ""):
    """The contact with this email, or a new customer. An existing contact is
    never changed by what someone typed on the booking page."""
    if email:
        found = contacts.search_contacts(email).filter(email__iexact=email).first()
        if found:
            return found
    return contacts.create_contact(name=name[:200], email=email, phone=phone[:50], is_customer=True)


def _check(appointment: Appointment) -> None:
    if appointment.ends_at <= appointment.starts_at:
        raise AppointmentError("An appointment must end after it starts.")


def save_appointment(appointment: Appointment, *, minutes: int | None = None) -> list[str]:
    """Save an appointment made or changed by staff. Returns warnings (outside
    hours, overlapping) that don't stop it being saved."""
    if (
        appointment.pk
        and Appointment.objects.filter(pk=appointment.pk, invoice_id__isnull=False).exists()
    ):
        raise AppointmentError("This appointment is on an invoice, so it can't be changed.")
    appointment.ends_at = appointment.starts_at + timedelta(
        minutes=minutes or appointment.service.duration
    )
    if appointment.contact_id:
        contact = appointment.contact
        appointment.name = appointment.name or contact.name
        appointment.email = appointment.email or contact.email
        appointment.phone = appointment.phone or contact.phone
    if not appointment.name:
        raise AppointmentError("Choose a customer or type their name.")
    _check(appointment)
    appointment.full_clean(exclude=["contact", "staff", "service"])
    appointment.save()
    return warnings_for(appointment)


@transaction.atomic
def book_online(service: Service, starts_at: datetime, *, name, email, phone="", note="", now=None):
    """A customer's booking from the public page. The time is checked again
    with the settings row locked, so two people can't take the last place."""
    cfg = BookingSettings.objects.select_for_update().get(pk=booking_settings().pk)
    if not cfg.online:
        raise AppointmentError("Online booking is switched off.")
    if not service.is_active or not service.is_public:
        raise AppointmentError("That service can't be booked online.")
    local = timezone.localtime(starts_at, business_tz())
    if starts_at not in free_slots(service, local.date(), now=now):
        raise AppointmentError("Sorry, that time has just been taken. Please choose another.")
    contact = contact_for(name, email, phone)
    appointment = Appointment(
        service=service,
        starts_at=starts_at,
        ends_at=starts_at + timedelta(minutes=service.duration),
        status=Status.CONFIRMED if cfg.approval == cfg.Approval.AUTO else Status.REQUESTED,
        source=Appointment.Source.ONLINE,
        contact=contact,
        name=name[:200],
        email=email,
        phone=phone[:50],
        note=note[:2000],
    )
    appointment.save()
    return appointment


STAFF_MOVES = {
    "confirm": (Status.CONFIRMED, (Status.REQUESTED,)),
    "done": (Status.DONE, (Status.REQUESTED, Status.CONFIRMED, Status.NO_SHOW)),
    "no_show": (Status.NO_SHOW, (Status.REQUESTED, Status.CONFIRMED, Status.DONE)),
    "cancel": (Status.CANCELLED, (Status.REQUESTED, Status.CONFIRMED)),
    "reopen": (Status.CONFIRMED, (Status.CANCELLED, Status.DONE, Status.NO_SHOW)),
}


def set_status(appointment: Appointment, move: str) -> Appointment:
    if move not in STAFF_MOVES:
        raise AppointmentError("Unknown change.")
    if appointment.is_invoiced:
        raise AppointmentError("This appointment is on an invoice, so it can't be changed.")
    to, allowed_from = STAFF_MOVES[move]
    if appointment.status not in allowed_from:
        raise AppointmentError(
            f"A {appointment.get_status_display().lower()} appointment can't be changed that way."
        )
    appointment.status = to
    appointment.save(update_fields=["status", "updated_at"])
    return appointment


def can_cancel_online(appointment: Appointment, *, now=None) -> bool:
    return appointment.is_active and appointment.starts_at > (now or timezone.now())


def cancel_online(appointment: Appointment, *, now=None) -> None:
    """The customer cancels with the link on their booking page."""
    if not can_cancel_online(appointment, now=now):
        raise AppointmentError("This appointment can't be cancelled any more.")
    appointment.status = Status.CANCELLED
    appointment.save(update_fields=["status", "updated_at"])


@transaction.atomic
def delete_appointment(appointment: Appointment) -> None:
    if appointment.is_invoiced:
        raise AppointmentError("This appointment is on an invoice, so it can't be deleted.")
    appointment.delete()


def delete_service(service: Service) -> None:
    if service.appointments.exists():
        raise AppointmentError(
            "This service has appointments, so it can't be deleted. Switch it off instead."
        )
    service.delete()


# --- invoices -----------------------------------------------------------------


def orders_on() -> bool:
    return modules.is_enabled("orders")


def can_invoice(appointment: Appointment) -> bool:
    return (
        orders_on()
        and not appointment.is_invoiced
        and appointment.status in (Status.CONFIRMED, Status.DONE)
        and appointment.contact_id is not None
        and appointment.service.price is not None
    )


@transaction.atomic
def invoice_appointment(appointment: Appointment, *, user=None) -> dict:
    """Make a draft invoice for the appointment at the service's price."""
    appointment = Appointment.objects.select_for_update().get(pk=appointment.pk)
    if not orders_on():
        raise AppointmentError("Switch on Orders to make invoices.")
    if appointment.is_invoiced:
        raise AppointmentError("This appointment is already on an invoice.")
    if appointment.contact_id is None:
        raise AppointmentError("Link the appointment to a customer first.")
    if appointment.service.price is None:
        raise AppointmentError("Set a price on the service first.")
    if appointment.status not in (Status.CONFIRMED, Status.DONE):
        raise AppointmentError("Only confirmed or done appointments go on invoices.")
    from modules.orders import services as orders

    when = timezone.localtime(appointment.starts_at, business_tz())
    line = {
        "description": f"{appointment.service.name}, {when:%d %b %Y %H:%M}"[:255],
        "quantity": 1,
        "unit": "",
        "unit_price": appointment.service.price,
    }
    try:
        invoice = orders.create_invoice(appointment.contact_id, [line], user=user)
    except orders.OrderError as error:
        raise AppointmentError(str(error)) from error
    made = orders.summary(invoice.pk)
    appointment.invoice_id = invoice.pk
    appointment.invoice_label = made["label"][:60]
    appointment.save(update_fields=["invoice_id", "invoice_label", "updated_at"])
    return made


# --- summaries ----------------------------------------------------------------


def summary(*, now=None, with_next=False) -> dict:
    now = now or timezone.now()
    tz = business_tz()
    start, end = day_bounds(timezone.localtime(now, tz).date(), tz)
    active = Appointment.objects.filter(status__in=Appointment.ACTIVE)
    upcoming = active.filter(starts_at__gte=now).select_related("service")
    counts = active.aggregate(
        today=Count("pk", filter=Q(starts_at__gte=start, starts_at__lt=end)),
        next_week=Count("pk", filter=Q(starts_at__gte=now, starts_at__lt=now + timedelta(days=7))),
        requested=Count("pk", filter=Q(status=Status.REQUESTED, starts_at__gte=now)),
    )
    if with_next:  # only the calendar shows it
        counts["next"] = upcoming.first()
    return counts


def agenda(first: date, days: int = 7, *, staff=None) -> list[dict]:
    """Each day from `first` with its appointments, cancelled ones included."""
    tz = business_tz()
    start, _ = day_bounds(first, tz)
    _, end = day_bounds(first + timedelta(days=days - 1), tz)
    found = {first + timedelta(days=i): [] for i in range(days)}
    for appointment in appointments(start=start, end=end, staff=staff):
        found.setdefault(timezone.localtime(appointment.starts_at, tz).date(), []).append(
            appointment
        )
    hours = hours_by_weekday()
    off = list(time_off(first))
    return [
        {
            "day": day,
            "appointments": items,
            "open": bool(hours[day.weekday()]) and not _off_on(day, off),
            "count": sum(1 for a in items if a.is_active),
        }
        for day, items in found.items()
    ]


def for_contact(contact, *, now=None) -> QuerySet:
    return appointments(start=now or timezone.now(), status=Appointment.ACTIVE).filter(
        Q(contact=contact)
    )


def contact_rows(page_key, instance):
    """Hook "page.extra_rows": the next appointment on a contact's page."""
    if page_key != "contacts.contact" or instance is None:
        return []
    upcoming = for_contact(instance).first()
    if upcoming is None:
        return []
    when = timezone.localtime(upcoming.starts_at, business_tz())
    return [("Next appointment", f"{upcoming.service.name}, {when:%a %d %b %Y, %H:%M}")]
