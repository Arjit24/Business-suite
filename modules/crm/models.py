"""Deals moving through pipeline stages, and the calls, meetings and tasks around them.

Leads are contacts marked as leads (shared Contacts). CRM uses
`contacts.services` for contacts and `modules.orders.services` for quotes.
"""

from decimal import Decimal

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models.functions import Lower
from django.urls import reverse
from django.utils import timezone

from core.models import Audited, BaseModel

ZERO = Decimal("0")


class Stage(Audited, BaseModel):
    class Outcome(models.TextChoices):
        OPEN = "open", "Still open"
        WON = "won", "Won"
        LOST = "lost", "Lost"

    name = models.CharField(max_length=50)
    position = models.PositiveIntegerField(default=0)
    probability = models.PositiveSmallIntegerField(
        "chance of winning (%)", default=0, validators=[MaxValueValidator(100)]
    )
    outcome = models.CharField(
        max_length=10,
        choices=Outcome.choices,
        default=Outcome.OPEN,
        help_text="Deals moved here are closed as won or lost.",
    )

    class Meta:
        ordering = ["position", "name"]
        constraints = [
            models.UniqueConstraint(
                Lower("name"),
                name="crm_stage_name_unique",
                violation_error_message="Another stage already has this name.",
            ),
        ]

    def __str__(self):
        return self.name

    @property
    def is_closed(self) -> bool:
        return self.outcome != self.Outcome.OPEN


class Deal(Audited, BaseModel):
    title = models.CharField(max_length=200)
    contact = models.ForeignKey("contacts.Contact", on_delete=models.PROTECT, related_name="+")
    stage = models.ForeignKey(Stage, on_delete=models.PROTECT, related_name="deals")
    value = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO, validators=[MinValueValidator(ZERO)]
    )
    currency = models.CharField(max_length=3, blank=True)
    expected_close = models.DateField("expected to close", null=True, blank=True)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    notes = models.TextField(blank=True)
    closed_on = models.DateField(null=True, blank=True)
    lost_reason = models.CharField("why it was lost", max_length=200, blank=True)
    quote_id = models.UUIDField(null=True, blank=True)  # an Orders quote, if one was made

    class Meta:
        ordering = ["stage__position", "-updated_at"]

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse("crm:deal", args=[self.pk])

    @property
    def is_open(self) -> bool:
        return not self.stage.is_closed

    @property
    def weighted_value(self) -> Decimal:
        return (self.value * self.stage.probability / Decimal("100")).quantize(Decimal("0.01"))


class Activity(Audited, BaseModel):
    class Kind(models.TextChoices):
        CALL = "call", "Call"
        EMAIL = "email", "Email"
        MEETING = "meeting", "Meeting"
        TASK = "task", "To-do"
        NOTE = "note", "Note"

    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.CALL)
    subject = models.CharField(max_length=200)
    notes = models.TextField(blank=True)
    deal = models.ForeignKey(
        Deal, on_delete=models.CASCADE, null=True, blank=True, related_name="activities"
    )
    contact = models.ForeignKey(
        "contacts.Contact", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    due_at = models.DateTimeField(
        "when", null=True, blank=True, help_text="For a follow-up: when it should happen."
    )
    done_at = models.DateTimeField(null=True, blank=True)
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta:
        ordering = ["done_at", "due_at", "-created_at"]
        verbose_name_plural = "activities"

    def __str__(self):
        return f"{self.get_kind_display()}: {self.subject}"

    @property
    def is_done(self) -> bool:
        return self.done_at is not None

    @property
    def is_overdue(self) -> bool:
        return bool(not self.is_done and self.due_at and self.due_at < timezone.now())
