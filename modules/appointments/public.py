"""The booking page customers use without an account.

Every view here is on PUBLIC_URL_NAMES. They answer 404 unless the module is on
(core.modules.ModuleGuardMiddleware); new bookings also need online booking on. A
customer reaches their booking again only with the secret link they get after
booking; nothing here lists or searches other people's appointments.
"""

from datetime import date
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_not_required
from django.core.cache import cache
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from modules.appointments import services
from modules.appointments.forms import BookingForm
from modules.appointments.models import Appointment

# Bookings from one address per hour; more are refused until the hour is up.
BOOKINGS_PER_HOUR = 10
DAYS_SHOWN = 21


def public_page(view):
    """Public, in the business's timezone, never cached or indexed. Booking
    links carry a secret, so other sites never get them as a referrer
    ("no-referrer" would also blank the Origin of our own forms, which fails
    the CSRF check)."""

    @login_not_required
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        with timezone.override(services.business_tz()):
            response = view(request, *args, **kwargs)
        response["Cache-Control"] = "private, no-store"
        response["Referrer-Policy"] = "same-origin"
        response["X-Robots-Tag"] = "noindex"
        return response

    return wrapper


def _online():
    cfg = services.booking_settings()
    if not cfg.online:
        raise Http404("Online booking is switched off.")
    return cfg


def _too_many(request) -> bool:
    key = f"appointments:booked:{request.META.get('REMOTE_ADDR', '')}"
    cache.add(key, 0, 3600)
    return cache.get(key, 0) >= BOOKINGS_PER_HOUR


def _count(request) -> None:
    key = f"appointments:booked:{request.META.get('REMOTE_ADDR', '')}"
    try:
        cache.incr(key)
    except ValueError:
        cache.set(key, 1, 3600)


@public_page
@require_safe
def book(request):
    cfg = _online()
    return render(
        request,
        "appointments/public/book.html",
        {"settings": cfg, "services": services.services(public_only=True)},
    )


@public_page
@require_http_methods(["GET", "POST"])
def book_service(request, pk):
    cfg = _online()
    service = get_object_or_404(services.services(public_only=True), pk=pk)
    days = services.free_days(service, limit=DAYS_SHOWN)
    try:
        day = date.fromisoformat(request.POST.get("day") or request.GET.get("day", ""))
    except ValueError:
        day = None
    if day not in days:
        day = next(iter(days), None)
    form = BookingForm(request.POST or None, slots=days.get(day, []))
    if request.method == "POST":
        if _too_many(request):
            form.add_error(None, "Too many bookings from here. Please try again later.")
        elif form.is_valid():
            data = form.cleaned_data
            try:
                appointment = services.book_online(
                    service,
                    data["slot"],
                    name=data["name"],
                    email=data["email"],
                    phone=data["phone"],
                    note=data["note"],
                )
            except services.AppointmentError as error:
                form.add_error(None, str(error))
            else:
                _count(request)
                return redirect("appointments:booking", token=appointment.token)
    return render(
        request,
        "appointments/public/book_service.html",
        {"settings": cfg, "service": service, "days": list(days), "day": day, "form": form},
    )


def _by_token(token) -> Appointment:
    return get_object_or_404(Appointment.objects.select_related("service"), token=token)


@public_page
@require_safe
def booking(request, token):
    # Works even with online booking switched off, so customers can still
    # see and cancel what they booked.
    cfg = services.booking_settings()
    appointment = _by_token(token)
    return render(
        request,
        "appointments/public/booking.html",
        {
            "settings": cfg,
            "appointment": appointment,
            "can_cancel": services.can_cancel_online(appointment),
        },
    )


@public_page
@require_POST
def booking_cancel(request, token):
    appointment = _by_token(token)
    try:
        services.cancel_online(appointment)
    except services.AppointmentError as error:
        messages.error(request, str(error))
    else:
        messages.success(request, "Your appointment is cancelled.")
    return redirect("appointments:booking", token=token)
