from datetime import datetime, time, timedelta
from decimal import Decimal as D
from zoneinfo import ZoneInfo

import pytest
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from contacts import services as contacts
from core.models import AuditEntry, BusinessProfile, User
from core.modules import disable, enable
from core.roles import Role, assign_role
from core.templatetags.suite_ui import extra_rows
from modules.appointments import public, services
from modules.appointments.models import (
    Appointment,
    BookingSettings,
    OpeningHours,
    Service,
    TimeOff,
)

pytestmark = pytest.mark.django_db

TZ = ZoneInfo("Asia/Kolkata")


@pytest.fixture(autouse=True)
def modules_on():
    enable("contacts")
    enable("orders")
    enable("appointments")
    profile = BusinessProfile.get()
    profile.name, profile.currency, profile.timezone = "Asha Salon", "INR", "Asia/Kolkata"
    profile.save()
    cache.clear()


@pytest.fixture
def day():
    """A day a week from now, open 9:00–12:00 like every day."""
    for weekday in range(7):
        OpeningHours.objects.create(weekday=weekday, opens=time(9), closes=time(12))
    return services.today() + timedelta(days=7)


@pytest.fixture
def cut():
    return Service.objects.create(name="Haircut", duration=60, price=D("500"))


@pytest.fixture
def online():
    cfg = BookingSettings.get()
    cfg.online = True
    cfg.save()
    return cfg


def person(name, role):
    user = User.objects.create_user(name)
    assign_role(user, role)
    return User.objects.get(pk=user.pk)


def at(day, hour, minute=0):
    return datetime.combine(day, time(hour, minute), tzinfo=TZ)


def hours_of(slots):
    return [timezone.localtime(s, TZ).strftime("%H:%M") for s in slots]


def booked(service, start, status=Appointment.Status.CONFIRMED, **fields):
    appointment = Appointment(
        service=service, starts_at=start, status=status, name=fields.pop("name", "Ravi"), **fields
    )
    services.save_appointment(appointment)
    return appointment


# --- free times -------------------------------------------------------------------


def test_slots_follow_opening_hours_in_business_time(day, cut):
    assert hours_of(services.free_slots(cut, day)) == ["09:00", "09:30", "10:00", "10:30", "11:00"]


def test_a_day_can_have_two_stretches(day, cut):
    OpeningHours.objects.create(weekday=day.weekday(), opens=time(14), closes=time(15))
    assert hours_of(services.free_slots(cut, day))[-1] == "14:00"


def test_booked_time_is_taken(day, cut):
    booked(cut, at(day, 10))
    assert hours_of(services.free_slots(cut, day)) == ["09:00", "11:00"]


def test_cancelled_appointments_free_the_time(day, cut):
    booked(cut, at(day, 10), status=Appointment.Status.CANCELLED)
    assert len(services.free_slots(cut, day)) == 5


def test_gap_after_keeps_time_free(day, cut):
    cut.buffer = 30
    cut.save()
    booked(cut, at(day, 10))
    # 10:00–11:00 plus 30 minutes; a 9:00 cut needs until 10:30 with its own gap.
    assert hours_of(services.free_slots(cut, day)) == []
    short = Service.objects.create(name="Beard trim", duration=30)
    assert hours_of(services.free_slots(short, day)) == ["09:00", "09:30", "11:30"]


def test_capacity_allows_overlaps(day, cut, online):
    online.capacity = 2
    online.save()
    booked(cut, at(day, 10))
    assert "10:00" in hours_of(services.free_slots(cut, day))
    booked(cut, at(day, 10))
    assert "10:00" not in hours_of(services.free_slots(cut, day))


def test_time_off_closes_the_day(day, cut):
    TimeOff.objects.create(starts_on=day - timedelta(days=1), ends_on=day, reason="Diwali")
    assert services.free_slots(cut, day) == []
    assert services.free_slots(cut, day + timedelta(days=1))


def test_notice_and_how_far_ahead(day, cut, online):
    now = at(day, 8, 30)
    assert hours_of(services.free_slots(cut, day, now=now)) == ["10:30", "11:00"]  # 2 hours' notice
    online.max_days_ahead = 3
    online.save()
    assert services.free_slots(cut, day) == []


def test_free_days_lists_only_days_with_times(day, cut):
    TimeOff.objects.create(starts_on=day, ends_on=day)
    days = services.free_days(cut)
    assert day not in days
    assert day + timedelta(days=1) in days
    assert len(services.free_days(cut, limit=3)) == 3


# --- staff ----------------------------------------------------------------------


def test_staff_booking_sets_end_and_warns(day, cut):
    first = booked(cut, at(day, 10))
    assert first.ends_at == at(day, 11)
    assert first.busy_until == at(day, 11)
    clash = Appointment(service=cut, starts_at=at(day, 10, 30), name="Meera")
    warnings = services.save_appointment(clash)
    assert "It overlaps other appointments at that time." in warnings
    late = Appointment(service=cut, starts_at=at(day, 18), name="Meera")
    assert services.save_appointment(late, minutes=45) == ["It's outside the opening hours."]
    assert late.minutes == 45


def test_contact_fills_in_the_customer(day, cut):
    asha = contacts.create_contact(name="Asha Rao", email="asha@example.com", phone="98")
    appointment = booked(cut, at(day, 9), name="", contact=asha)
    assert (appointment.name, appointment.email, appointment.phone) == (
        "Asha Rao",
        "asha@example.com",
        "98",
    )
    with pytest.raises(services.AppointmentError):
        services.save_appointment(Appointment(service=cut, starts_at=at(day, 9)))


def test_status_moves(day, cut):
    appointment = booked(cut, at(day, 9), status=Appointment.Status.REQUESTED)
    services.set_status(appointment, "confirm")
    services.set_status(appointment, "done")
    assert appointment.status == Appointment.Status.DONE
    with pytest.raises(services.AppointmentError):
        services.set_status(appointment, "confirm")
    with pytest.raises(services.AppointmentError):
        services.set_status(appointment, "explode")
    services.set_status(appointment, "reopen")
    assert appointment.is_active


def test_calendar_and_form_for_staff(client, day, cut):
    booked(cut, at(day, 10), name="Meera")
    client.force_login(person("ravi", Role.STAFF))
    page = client.get(reverse("appointments:index"), {"week": day.isoformat()})
    assert page.status_code == 200
    assert b"Meera" in page.content and b"10:00" in page.content
    response = client.post(
        reverse("appointments:create"),
        {
            "service": cut.pk,
            "date": day.isoformat(),
            "start": "11:00",
            "name": "Kiran",
            "status": "confirmed",
        },
    )
    made = Appointment.objects.get(name="Kiran")
    assert response.status_code == 302 and response["Location"] == made.get_absolute_url()
    assert made.starts_at == at(day, 11)
    assert client.get(made.get_absolute_url()).status_code == 200
    # Staff don't set up services, hours or the booking page.
    assert client.get(reverse("appointments:services")).status_code == 403
    assert client.get(reverse("appointments:hours")).status_code == 403
    assert client.post(reverse("appointments:delete", args=[made.pk])).status_code == 403


def test_manager_sets_hours_services_and_settings(client):
    client.force_login(person("meera", Role.MANAGER))
    client.post(reverse("appointments:hours"), {"weekday": 0, "opens": "09:00", "closes": "13:00"})
    assert OpeningHours.objects.filter(weekday=0).exists()
    response = client.post(
        reverse("appointments:hours"), {"weekday": 1, "opens": "13:00", "closes": "09:00"}
    )
    assert response.status_code == 200 and not OpeningHours.objects.filter(weekday=1).exists()
    client.post(
        reverse("appointments:service_create"),
        {
            "name": "Facial",
            "duration": 45,
            "buffer": 0,
            "is_public": "on",
            "is_active": "on",
            "position": 0,
        },
    )
    assert Service.objects.filter(name="Facial").exists()
    client.post(
        reverse("appointments:settings"),
        {
            "online": "on",
            "approval": "auto",
            "capacity": 1,
            "slot_step": 15,
            "min_notice": 2,
            "max_days_ahead": 30,
        },
    )
    assert BookingSettings.get().online and BookingSettings.get().slot_step == 15
    assert b"/appointments/book/" in client.get(reverse("appointments:settings")).content


def test_service_in_use_cant_be_deleted(day, cut):
    booked(cut, at(day, 9))
    with pytest.raises(services.AppointmentError):
        services.delete_service(cut)


def test_invoice_an_appointment(day, cut):
    asha = contacts.create_contact(name="Asha Rao", is_customer=True)
    appointment = booked(cut, at(day, 9), contact=asha)
    assert services.can_invoice(appointment)
    made = services.invoice_appointment(appointment, user=None)
    appointment.refresh_from_db()
    assert appointment.invoice_id == made["id"] and made["total"] == D("500")
    assert not services.can_invoice(appointment)
    with pytest.raises(services.AppointmentError):
        services.set_status(appointment, "cancel")
    with pytest.raises(services.AppointmentError):
        services.save_appointment(appointment)
    with pytest.raises(services.AppointmentError):
        services.delete_appointment(appointment)


def test_no_invoice_without_orders(day, cut):
    asha = contacts.create_contact(name="Asha Rao", is_customer=True)
    appointment = booked(cut, at(day, 9), contact=asha)
    disable("orders")
    assert not services.can_invoice(appointment)
    with pytest.raises(services.AppointmentError):
        services.invoice_appointment(appointment)


def test_next_appointment_shows_on_the_contact(day, cut):
    asha = contacts.create_contact(name="Asha Rao")
    assert extra_rows("contacts.contact", asha) == []
    booked(cut, at(day, 9), contact=asha)
    [(label, value)] = extra_rows("contacts.contact", asha)
    assert label == "Next appointment" and value.startswith("Haircut") and "09:00" in value


def test_dashboard_shows_appointments(client):
    client.force_login(person("ravi", Role.STAFF))
    assert b"Appointments today" in client.get(reverse("dashboard_panels")).content


# --- booking online ---------------------------------------------------------------


def test_online_booking_makes_a_request_and_a_customer(day, cut, online):
    appointment = services.book_online(
        cut, at(day, 10), name="Kiran", email="kiran@example.com", phone="99"
    )
    assert appointment.status == Appointment.Status.REQUESTED
    assert appointment.source == Appointment.Source.ONLINE
    assert appointment.contact.is_customer and appointment.contact.email == "kiran@example.com"
    with pytest.raises(services.AppointmentError, match="just been taken"):
        services.book_online(cut, at(day, 10), name="Other", email="o@example.com")


def test_online_booking_reuses_a_contact_without_changing_it(day, cut, online):
    asha = contacts.create_contact(name="Asha Rao", email="asha@example.com", phone="1")
    online.approval = online.Approval.AUTO
    online.save()
    appointment = services.book_online(
        cut, at(day, 9), name="Someone Else", email="ASHA@example.com", phone="2"
    )
    asha.refresh_from_db()
    assert appointment.contact_id == asha.pk and asha.name == "Asha Rao" and asha.phone == "1"
    assert appointment.status == Appointment.Status.CONFIRMED


def test_online_booking_needs_it_on_and_a_public_service(day, cut, online):
    cut.is_public = False
    cut.save()
    with pytest.raises(services.AppointmentError):
        services.book_online(cut, at(day, 9), name="K", email="k@example.com")
    cut.is_public = True
    cut.save()
    online.online = False
    online.save()
    with pytest.raises(services.AppointmentError):
        services.book_online(cut, at(day, 9), name="K", email="k@example.com")


def test_booking_token_is_not_in_the_audit_log(day, cut, online):
    appointment = services.book_online(cut, at(day, 9), name="K", email="k@example.com")
    entry = AuditEntry.objects.filter(object_id=str(appointment.pk)).first()
    assert appointment.token not in str(entry.changes)


def test_booking_pages_are_off_until_switched_on(client, cut):
    assert client.get(reverse("appointments:book")).status_code == 404
    BookingSettings.objects.update(online=True)
    assert client.get(reverse("appointments:book")).status_code == 200
    disable("appointments")
    assert client.get(reverse("appointments:book")).status_code == 404


def test_book_page_lists_public_services(client, cut, online):
    Service.objects.create(name="Staff only thing", is_public=False)
    Service.objects.create(name="Old thing", is_active=False)
    page = client.get(reverse("appointments:book"))
    assert b"Haircut" in page.content
    assert b"Staff only" not in page.content and b"Old thing" not in page.content
    assert page["Cache-Control"] == "private, no-store"
    hidden = Service.objects.get(name="Staff only thing")
    assert client.get(reverse("appointments:book_service", args=[hidden.pk])).status_code == 404


def booking_form(day, hour=10, **extra):
    return {
        "day": day.isoformat(),
        "slot": at(day, hour).isoformat(),
        "name": "Kiran",
        "email": "kiran@example.com",
        "phone": "",
        "note": "First visit",
        "website": "",
        **extra,
    }


def test_customer_books_sees_and_cancels(client, day, cut, online):
    url = reverse("appointments:book_service", args=[cut.pk])
    page = client.get(url, {"day": day.isoformat()})
    assert page.status_code == 200 and b"10:00" in page.content
    response = client.post(url, booking_form(day))
    appointment = Appointment.objects.get()
    booking_url = reverse("appointments:booking", args=[appointment.token])
    assert response.status_code == 302 and response["Location"] == booking_url
    assert appointment.starts_at == at(day, 10) and appointment.note == "First visit"
    page = client.get(booking_url)
    assert b"we&#x27;ve got your request" in page.content or b"got your request" in page.content
    assert page["Referrer-Policy"] == "same-origin"
    client.post(reverse("appointments:booking_cancel", args=[appointment.token]))
    appointment.refresh_from_db()
    assert appointment.status == Appointment.Status.CANCELLED
    assert client.get(reverse("appointments:booking", args=["not-a-token"])).status_code == 404


def test_taken_or_made_up_times_are_refused(client, day, cut, online):
    url = reverse("appointments:book_service", args=[cut.pk])
    booked(cut, at(day, 10))
    response = client.post(url, booking_form(day, 10))
    assert response.status_code == 200 and Appointment.objects.count() == 1
    response = client.post(url, booking_form(day, 15))  # outside the hours
    assert response.status_code == 200 and Appointment.objects.count() == 1


def test_bots_and_floods_are_refused(client, day, cut, online, monkeypatch):
    url = reverse("appointments:book_service", args=[cut.pk])
    client.post(url, booking_form(day, website="http://spam.example"))
    assert not Appointment.objects.exists()
    monkeypatch.setattr(public, "BOOKINGS_PER_HOUR", 1)
    client.post(url, booking_form(day, 9))
    response = client.post(url, booking_form(day, 11))
    assert Appointment.objects.count() == 1
    assert b"Too many bookings" in response.content


def test_past_bookings_cant_be_cancelled(day, cut):
    past = booked(cut, timezone.now() - timedelta(days=1))
    assert not services.can_cancel_online(past)
    with pytest.raises(services.AppointmentError):
        services.cancel_online(past)


def test_booking_page_shows_the_logo(client, cut, online):
    from core import logo
    from core.testing import logo_upload

    page = client.get(reverse("appointments:book")).content.decode()
    fallback = '<img src="/static/suite/icon-180.png"'
    assert fallback in page and "/logo/" not in page
    logo.save(logo_upload())
    page = client.get(reverse("appointments:book")).content.decode()
    assert 'src="/logo/?v=' in page and fallback not in page
    assert client.get("/logo/").content.startswith(b"\x89PNG")  # served without sign-in
