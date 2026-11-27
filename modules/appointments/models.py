"""Appointments: services people can book, when the business is open, and the
bookings themselves, made by staff or by customers on the public booking page.

Times are stored in UTC like everything else and shown in the business's
timezone (BusinessProfile.timezone). An appointment keeps the customer's
name, email and phone as given, and a link to their contact.
"""

import secrets
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models.functions import Lower
from django.urls import reverse

from core.models import Audited, BaseModel

ZERO = Decimal("0")


def new_token() -> str:
    """The secret in a customer's link to their booking."""
    return secrets.token_urlsafe(24)


class Service(Audited, BaseModel):
    """Something that can be booked: "Haircut, 30 minutes"."""

    name = models.CharField(max_length=100)
    description = models.TextField(blank=True, help_text="Shown on the booking page.")
    duration = models.PositiveIntegerField(
        "length (minutes)", default=30, validators=[MinValueValidator(5), MaxValueValidator(720)]
    )
    buffer = models.PositiveIntegerField(
        "gap after (minutes)",
        default=0,
        validators=[MaxValueValidator(240)],
        help_text="Time kept free after each appointment, to tidy up or travel.",
    )
    price = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(ZERO)],
        help_text="Optional. Used when you put the appointment on an invoice.",
    )
    is_public = models.BooleanField(
        "bookable online", default=True, help_text="Customers can book it on the booking page."
    )
    is_active = models.BooleanField("active", default=True)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["position", "name"]
        constraints = [
            models.UniqueConstraint(
                Lower("name"),
                name="appointments_service_name_unique",
                violation_error_message="There's already a service with this name.",
            )
        ]

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("appointments:service_edit", args=[self.pk])


class OpeningHours(Audited, BaseModel):
    """One stretch of time the business takes appointments on a weekday. A day
    can have several (9:00–13:00 and 14:00–18:00); a day with none is closed."""

    class Weekday(models.IntegerChoices):
        MONDAY = 0, "Monday"
        TUESDAY = 1, "Tuesday"
        WEDNESDAY = 2, "Wednesday"
        THURSDAY = 3, "Thursday"
        FRIDAY = 4, "Friday"
        SATURDAY = 5, "Saturday"
        SUNDAY = 6, "Sunday"

    weekday = models.PositiveSmallIntegerField(choices=Weekday.choices)
    opens = models.TimeField()
    closes = models.TimeField()

    class Meta:
        ordering = ["weekday", "opens"]
        verbose_name_plural = "opening hours"

    def __str__(self):
        return f"{self.get_weekday_display()} {self.opens:%H:%M}–{self.closes:%H:%M}"

    def clean(self):
        if self.opens is not None and self.closes is not None and self.closes <= self.opens:
            raise ValidationError({"closes": "Closing time must be after opening time."})


class TimeOff(Audited, BaseModel):
    """Days with no appointments: holidays, a day off, the shop being shut."""

    starts_on = models.DateField("from")
    ends_on = models.DateField("to", help_text="The last day off (the same day for one day).")
    reason = models.CharField(max_length=100, blank=True)

    class Meta:
        ordering = ["starts_on"]
        verbose_name_plural = "time off"

    def __str__(self):
        return f"{self.starts_on}–{self.ends_on} {self.reason}".strip()

    def clean(self):
        if self.starts_on and self.ends_on and self.ends_on < self.starts_on:
            raise ValidationError({"ends_on": "The last day can't be before the first."})


class BookingSettings(Audited, BaseModel):
    """How the public booking page works. There is exactly one row; use
    `BookingSettings.get()`."""

    class Approval(models.TextChoices):
        AUTO = "auto", "Confirm bookings straight away"
        MANUAL = "manual", "I confirm each booking myself"

    singleton = models.BooleanField(default=True, editable=False, unique=True)
    online = models.BooleanField(
        "take bookings online",
        default=False,
        help_text="Customers can book at the booking page, without an account.",
    )
    approval = models.CharField(
        "new online bookings", max_length=10, choices=Approval.choices, default=Approval.MANUAL
    )
    capacity = models.PositiveSmallIntegerField(
        "appointments at the same time",
        default=1,
        validators=[MinValueValidator(1), MaxValueValidator(50)],
        help_text="How many customers you can see at once (chairs, rooms, staff).",
    )
    slot_step = models.PositiveSmallIntegerField(
        "start times every (minutes)",
        default=30,
        validators=[MinValueValidator(5), MaxValueValidator(240)],
    )
    min_notice = models.PositiveSmallIntegerField(
        "book at least (hours ahead)", default=2, validators=[MaxValueValidator(24 * 30)]
    )
    max_days_ahead = models.PositiveSmallIntegerField(
        "book up to (days ahead)",
        default=60,
        validators=[MinValueValidator(1), MaxValueValidator(365)],
    )
    message = models.TextField(
        "message on the booking page",
        blank=True,
        help_text="For example where to find you, or what to bring.",
    )

    audit_exclude = frozenset({"singleton"})

    class Meta:
        verbose_name_plural = "booking settings"

    def __str__(self):
        return "Booking settings"

    @classmethod
    def get(cls) -> "BookingSettings":
        found, _ = cls.objects.get_or_create(singleton=True)
        return found


class Appointment(Audited, BaseModel):
    class Status(models.TextChoices):
        REQUESTED = "requested", "Requested"
        CONFIRMED = "confirmed", "Confirmed"
        DONE = "done", "Done"
        NO_SHOW = "no_show", "Didn't come"
        CANCELLED = "cancelled", "Cancelled"

    class Source(models.TextChoices):
        STAFF = "staff", "Added by staff"
        ONLINE = "online", "Booked online"

    # Statuses that take up a slot.
    ACTIVE = (Status.REQUESTED, Status.CONFIRMED)

    service = models.ForeignKey(Service, on_delete=models.PROTECT, related_name="appointments")
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    # ends_at plus the service's gap: what the appointment keeps busy.
    busy_until = models.DateTimeField(editable=False)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.CONFIRMED)
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.STAFF)
    contact = models.ForeignKey(
        "contacts.Contact",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="customer",
    )
    name = models.CharField("customer name", max_length=200)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=50, blank=True)
    note = models.TextField(blank=True, help_text="What the customer wrote, or your own note.")
    staff = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="with",
    )
    token = models.CharField(max_length=40, unique=True, default=new_token, editable=False)
    invoice_id = models.UUIDField(null=True, blank=True)
    invoice_label = models.CharField(max_length=60, blank=True)

    audit_redact = frozenset({"token"})
    audit_exclude = frozenset({"busy_until"})

    class Meta:
        ordering = ["starts_at"]
        indexes = [models.Index(fields=["starts_at", "status"])]

    def __str__(self):
        return f"{self.service} for {self.name}"

    def get_absolute_url(self):
        return reverse("appointments:appointment", args=[self.pk])

    def save(self, *args, **kwargs):
        if self.starts_at and self.ends_at:
            buffer = self.service.buffer if self.service_id else 0
            self.busy_until = self.ends_at + timedelta(minutes=buffer)
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and "ends_at" in update_fields:
            kwargs["update_fields"] = {*update_fields, "busy_until"}
        super().save(*args, **kwargs)

    @property
    def is_active(self) -> bool:
        return self.status in self.ACTIVE

    @property
    def is_invoiced(self) -> bool:
        return self.invoice_id is not None

    @property
    def minutes(self) -> int:
        return int((self.ends_at - self.starts_at).total_seconds() // 60)
