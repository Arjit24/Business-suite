from datetime import date, datetime, timedelta
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import permission_required
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from modules.appointments import services
from modules.appointments.forms import (
    AppointmentForm,
    BookingSettingsForm,
    OpeningHoursForm,
    ServiceForm,
    TimeOffForm,
)
from modules.appointments.models import Appointment, OpeningHours, Service, TimeOff

VIEW = "appointments.view_appointments"
BOOK = "appointments.book_appointments"
MANAGE = "appointments.manage_appointments"


def in_business_time(view):
    """Show and read times in the business's timezone on this page."""

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        with timezone.override(services.business_tz()):
            return view(request, *args, **kwargs)

    return wrapper


def _week(request) -> date:
    try:
        return services.week_start(date.fromisoformat(request.GET.get("week", "")))
    except ValueError:
        return services.week_start(services.today())


@permission_required(VIEW, raise_exception=True)
@require_safe
@in_business_time
def calendar(request):
    first = _week(request)
    mine = request.GET.get("mine") == "1"
    now = timezone.now()
    requested = services.appointments(start=now, status=Appointment.Status.REQUESTED)
    return render(
        request,
        "appointments/calendar.html",
        {
            "days": services.agenda(first, 7, staff=request.user if mine else None),
            "first": first,
            "last": first + timedelta(days=6),
            "previous": first - timedelta(days=7),
            "next": first + timedelta(days=7),
            "this_week": services.week_start(services.today()),
            "today": services.today(),
            "mine": mine,
            "summary": services.summary(now=now, with_next=True),
            "requested": requested[:20],
            "has_services": services.services(active_only=True).exists(),
            "settings": services.booking_settings(),
        },
    )


@permission_required(VIEW, raise_exception=True)
@require_safe
@in_business_time
def appointment_detail(request, pk):
    appointment = get_object_or_404(
        Appointment.objects.select_related("service", "contact", "staff"), pk=pk
    )
    invoice = None
    if appointment.invoice_id and services.orders_on():
        from modules.orders import services as orders

        invoice = orders.summary(appointment.invoice_id)
    return render(
        request,
        "appointments/appointment.html",
        {
            "appointment": appointment,
            "warnings": services.warnings_for(appointment),
            "moves": _moves(appointment) if request.user.has_perm(BOOK) else [],
            "can_invoice": request.user.has_perm(MANAGE) and services.can_invoice(appointment),
            "invoice": invoice,
            "booking_url": request.build_absolute_uri(
                reverse("appointments:booking", args=[appointment.token])
            )
            if appointment.source == Appointment.Source.ONLINE
            else "",
        },
    )


MOVE_LABELS = {
    "confirm": ("Confirm", "check"),
    "done": ("Mark done", "circle-check"),
    "no_show": ("Didn't come", "circle-alert"),
    "cancel": ("Cancel", "x"),
    "reopen": ("Reopen", "rotate-ccw"),
}


def _moves(appointment):
    if appointment.is_invoiced:
        return []
    return [
        {"move": move, "label": MOVE_LABELS[move][0], "icon": MOVE_LABELS[move][1]}
        for move, (_to, allowed) in services.STAFF_MOVES.items()
        if appointment.status in allowed
    ]


def _initial_start(request):
    try:
        moment = datetime.fromisoformat(request.GET.get("start", ""))
    except ValueError:
        return None
    if timezone.is_naive(moment):
        moment = moment.replace(tzinfo=services.business_tz())
    return moment


@permission_required(BOOK, raise_exception=True)
@require_http_methods(["GET", "POST"])
@in_business_time
def appointment_edit(request, pk=None):
    appointment = get_object_or_404(Appointment, pk=pk) if pk else None
    if appointment and appointment.is_invoiced:
        messages.error(request, "This appointment is on an invoice, so it can't be changed.")
        return redirect(appointment)
    initial = {}
    if not appointment:
        if request.GET.get("service"):
            initial["service"] = services.services().filter(pk=request.GET["service"]).first()
        if request.GET.get("contact"):
            from contacts import services as contacts

            initial["contact"] = contacts.get_contact(request.GET["contact"])
    form = AppointmentForm(
        request.POST or None,
        instance=appointment,
        initial=initial,
        initial_start=None if appointment else _initial_start(request),
    )
    if request.method == "POST" and form.is_valid():
        try:
            saved = form.save()
            warnings = services.save_appointment(saved, minutes=form.cleaned_data.get("minutes"))
        except services.AppointmentError as error:
            form.add_error(None, str(error))
        else:
            messages.success(request, f"Saved the appointment for {saved.name}.")
            for warning in warnings:
                messages.warning(request, warning)
            return redirect(saved)
    return render(request, "appointments/form.html", {"form": form, "appointment": appointment})


@permission_required(BOOK, raise_exception=True)
@require_POST
def appointment_status(request, pk):
    appointment = get_object_or_404(Appointment, pk=pk)
    try:
        services.set_status(appointment, request.POST.get("move", ""))
    except services.AppointmentError as error:
        messages.error(request, str(error))
    else:
        messages.success(
            request, f"The appointment is now {appointment.get_status_display().lower()}."
        )
    return redirect(appointment)


@permission_required(MANAGE, raise_exception=True)
@require_POST
def appointment_delete(request, pk):
    appointment = get_object_or_404(Appointment, pk=pk)
    try:
        services.delete_appointment(appointment)
    except services.AppointmentError as error:
        messages.error(request, str(error))
        return redirect(appointment)
    messages.success(request, f"Deleted the appointment for {appointment.name}.")
    return redirect("appointments:index")


@permission_required(MANAGE, raise_exception=True)
@require_POST
def appointment_invoice(request, pk):
    appointment = get_object_or_404(Appointment.objects.select_related("service"), pk=pk)
    try:
        made = services.invoice_appointment(appointment, user=request.user)
    except services.AppointmentError as error:
        messages.error(request, str(error))
        return redirect(appointment)
    messages.success(request, f"{made['label']} made from the appointment.")
    return redirect(made["url"])


# --- services -------------------------------------------------------------------


@permission_required(MANAGE, raise_exception=True)
@require_safe
def service_list(request):
    return render(request, "appointments/services.html", {"services": services.services()})


@permission_required(MANAGE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def service_edit(request, pk=None):
    service = get_object_or_404(Service, pk=pk) if pk else None
    form = ServiceForm(request.POST or None, instance=service)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, f"Saved “{form.instance.name}”.")
        return redirect("appointments:services")
    return render(request, "appointments/service_form.html", {"form": form, "service": service})


@permission_required(MANAGE, raise_exception=True)
@require_POST
def service_delete(request, pk):
    service = get_object_or_404(Service, pk=pk)
    try:
        services.delete_service(service)
    except services.AppointmentError as error:
        messages.error(request, str(error))
    else:
        messages.success(request, f"Deleted “{service.name}”.")
    return redirect("appointments:services")


# --- opening hours and time off ---------------------------------------------------


@permission_required(MANAGE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def hours(request):
    form = OpeningHoursForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, f"Added {form.instance}.")
        return redirect("appointments:hours")
    by_day = services.hours_by_weekday()
    return render(
        request,
        "appointments/hours.html",
        {
            "form": form,
            "off_form": TimeOffForm(),
            "week": [
                {"name": label, "rows": by_day[value]}
                for value, label in OpeningHours.Weekday.choices
            ],
            "time_off": services.time_off(services.today()),
        },
    )


@permission_required(MANAGE, raise_exception=True)
@require_POST
def hours_delete(request, pk):
    row = get_object_or_404(OpeningHours, pk=pk)
    row.delete()
    messages.success(request, f"Removed {row}.")
    return redirect("appointments:hours")


@permission_required(MANAGE, raise_exception=True)
@require_POST
def time_off_create(request):
    form = TimeOffForm(request.POST)
    if form.is_valid():
        form.save()
        messages.success(request, "Time off added.")
    else:
        for errors in form.errors.values():
            for error in errors:
                messages.error(request, error)
    return redirect("appointments:hours")


@permission_required(MANAGE, raise_exception=True)
@require_POST
def time_off_delete(request, pk):
    get_object_or_404(TimeOff, pk=pk).delete()
    messages.success(request, "Time off removed.")
    return redirect("appointments:hours")


# --- booking page settings ---------------------------------------------------------


@permission_required(MANAGE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def booking_settings(request):
    form = BookingSettingsForm(request.POST or None, instance=services.booking_settings())
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Booking page settings saved.")
        return redirect("appointments:settings")
    return render(
        request,
        "appointments/settings.html",
        {
            "form": form,
            "book_url": request.build_absolute_uri(reverse("appointments:book")),
            "has_hours": OpeningHours.objects.exists(),
            "public_services": services.services(public_only=True).count(),
        },
    )
