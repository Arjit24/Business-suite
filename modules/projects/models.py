"""Projects, their tasks, and time spent on them.

A time entry with `started_at` set is a running timer: stopping it works
out the hours. Billable hours can be put on an Orders invoice; the entry
then keeps the invoice's id (not a foreign key: Projects never reads
Orders' tables) and can't be changed any more.
"""

from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from core.models import Audited, BaseModel

ZERO = Decimal("0")
HOURS = {"max_digits": 7, "decimal_places": 2}


class Project(Audited, BaseModel):
    class Status(models.TextChoices):
        PLANNED = "planned", "Planned"
        ACTIVE = "active", "Active"
        ON_HOLD = "on_hold", "On hold"
        DONE = "done", "Done"
        CANCELLED = "cancelled", "Cancelled"

    name = models.CharField(max_length=200)
    code = models.CharField(max_length=20, blank=True, help_text="A short reference, e.g. WEB-01.")
    contact = models.ForeignKey(
        "contacts.Contact",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="customer",
        help_text="Who the work is for. Needed to invoice the time.",
    )
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.ACTIVE)
    start_date = models.DateField(null=True, blank=True)
    due_date = models.DateField("deadline", null=True, blank=True)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="project lead",
    )
    hourly_rate = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(ZERO)],
        help_text="Charged for billable hours.",
    )
    budget_hours = models.DecimalField(
        "hours budgeted", null=True, blank=True, validators=[MinValueValidator(ZERO)], **HOURS
    )
    description = models.TextField(blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return f"{self.code} · {self.name}" if self.code else self.name

    def get_absolute_url(self):
        return reverse("projects:project", args=[self.pk])

    @property
    def is_open(self) -> bool:
        return self.status in (self.Status.PLANNED, self.Status.ACTIVE, self.Status.ON_HOLD)

    @property
    def is_late(self) -> bool:
        return bool(self.is_open and self.due_date and self.due_date < timezone.localdate())

    def clean(self):
        super().clean()
        if self.start_date and self.due_date and self.due_date < self.start_date:
            raise ValidationError({"due_date": "The deadline is before the start."})


class Task(Audited, BaseModel):
    class Status(models.TextChoices):
        TODO = "todo", "To do"
        DOING = "doing", "In progress"
        WAITING = "waiting", "Waiting"
        DONE = "done", "Done"

    class Priority(models.TextChoices):
        LOW = "low", "Low"
        NORMAL = "normal", "Normal"
        HIGH = "high", "High"

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="tasks")
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.TODO)
    priority = models.CharField(max_length=10, choices=Priority.choices, default=Priority.NORMAL)
    assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    due_date = models.DateField(null=True, blank=True)
    estimate_hours = models.DecimalField(
        "estimate (hours)", null=True, blank=True, validators=[MinValueValidator(ZERO)], **HOURS
    )
    position = models.PositiveIntegerField(default=0)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["position", "due_date", "created_at"]

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse("projects:task", args=[self.pk])

    @property
    def is_done(self) -> bool:
        return self.status == self.Status.DONE

    @property
    def is_overdue(self) -> bool:
        return bool(not self.is_done and self.due_date and self.due_date < timezone.localdate())


class TimeEntry(Audited, BaseModel):
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="time_entries")
    task = models.ForeignKey(
        Task, on_delete=models.SET_NULL, null=True, blank=True, related_name="time_entries"
    )
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    date = models.DateField(default=timezone.localdate)
    hours = models.DecimalField(
        default=ZERO, validators=[MinValueValidator(ZERO), MaxValueValidator(24)], **HOURS
    )
    note = models.CharField(max_length=255, blank=True)
    billable = models.BooleanField(default=True)
    started_at = models.DateTimeField(null=True, blank=True)  # set while the timer runs
    invoice_id = models.UUIDField(null=True, blank=True)  # the Orders invoice it went on
    invoice_label = models.CharField(max_length=60, blank=True)

    class Meta:
        ordering = ["-date", "-created_at"]
        verbose_name_plural = "time entries"
        constraints = [
            models.UniqueConstraint(
                fields=["user"],
                condition=Q(started_at__isnull=False),
                name="projects_one_running_timer_per_user",
                violation_error_message="A timer is already running.",
            ),
        ]

    def __str__(self):
        return f"{self.hours} h on {self.project} ({self.date:%Y-%m-%d})"

    @property
    def is_running(self) -> bool:
        return self.started_at is not None

    @property
    def is_invoiced(self) -> bool:
        return self.invoice_id is not None
