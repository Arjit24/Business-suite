"""Leave: kinds of leave with a yearly allowance, requests and their approval,
public holidays and the business's working days.

Employees live in the People module; a request keeps the employee's id (not a
foreign key) and their name as it was, and is reached through people.services.
"""

from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models.functions import Lower
from django.urls import reverse

from core.models import Audited, BaseModel

ZERO = Decimal("0")


class LeaveType(Audited, BaseModel):
    name = models.CharField(max_length=60)
    allowance = models.DecimalField(
        "days a year",
        max_digits=5,
        decimal_places=1,
        null=True,
        blank=True,
        validators=[MinValueValidator(ZERO), MaxValueValidator(Decimal("366"))],
        help_text="Leave empty if it isn't counted (unpaid leave, for example).",
    )
    paid = models.BooleanField(default=True)
    needs_approval = models.BooleanField(
        default=True, help_text="Off: it's recorded straight away (sick leave, for example)."
    )
    is_active = models.BooleanField("active", default=True)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["position", "name"]
        constraints = [
            models.UniqueConstraint(
                Lower("name"),
                name="leave_type_name_unique",
                violation_error_message="There's already a kind of leave with this name.",
            )
        ]

    def __str__(self):
        return self.name

    @property
    def is_counted(self) -> bool:
        return self.allowance is not None


class Holiday(Audited, BaseModel):
    """A public holiday: nobody works, so it doesn't count as a day of leave."""

    date = models.DateField(unique=True)
    name = models.CharField(max_length=100)

    class Meta:
        ordering = ["date"]

    def __str__(self):
        return f"{self.name} ({self.date:%d %b %Y})"


class LeaveSettings(Audited, BaseModel):
    """Working days and when the leave year starts. One row; use `get()`."""

    singleton = models.BooleanField(default=True, editable=False, unique=True)
    # Weekday numbers, Monday = 0: "0,1,2,3,4" is Monday to Friday.
    working_days = models.CharField(max_length=20, default="0,1,2,3,4")
    year_starts = models.PositiveSmallIntegerField(
        "the leave year starts in",
        default=1,
        choices=[
            (m, name)
            for m, name in enumerate(
                [
                    "January",
                    "February",
                    "March",
                    "April",
                    "May",
                    "June",
                    "July",
                    "August",
                    "September",
                    "October",
                    "November",
                    "December",
                ],
                start=1,
            )
        ],
        help_text="Allowances start again each year from this month.",
    )

    audit_exclude = frozenset({"singleton"})

    class Meta:
        verbose_name_plural = "leave settings"

    def __str__(self):
        return "Leave settings"

    @classmethod
    def get(cls) -> "LeaveSettings":
        found, _ = cls.objects.get_or_create(singleton=True)
        return found

    @property
    def weekdays(self) -> set[int]:
        return {int(d) for d in self.working_days.split(",") if d.strip().isdigit()}


class Adjustment(Audited, BaseModel):
    """Days added to (or taken off) someone's allowance for one leave year:
    days carried over, extra days agreed, a part year."""

    employee_id = models.UUIDField(db_index=True)
    leave_type = models.ForeignKey(LeaveType, on_delete=models.CASCADE, related_name="+")
    year_start = models.DateField(help_text="The first day of the leave year it's for.")
    days = models.DecimalField(
        max_digits=5, decimal_places=1, help_text="Negative to take days off the allowance."
    )
    reason = models.CharField(max_length=200)
    made_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        ordering = ["-year_start", "-created_at"]

    def __str__(self):
        return f"{self.days:+} {self.leave_type} ({self.reason})"


class LeaveRequest(Audited, BaseModel):
    class Status(models.TextChoices):
        PENDING = "pending", "Waiting for approval"
        APPROVED = "approved", "Approved"
        DECLINED = "declined", "Declined"
        CANCELLED = "cancelled", "Cancelled"

    # Statuses that take days from the allowance and block the same dates.
    LIVE = (Status.PENDING, Status.APPROVED)

    employee_id = models.UUIDField(db_index=True)
    employee_name = models.CharField(max_length=200)
    leave_type = models.ForeignKey(LeaveType, on_delete=models.PROTECT, related_name="requests")
    starts_on = models.DateField("from")
    ends_on = models.DateField("to", help_text="The last day off.")
    half_day = models.BooleanField(default=False, help_text="Only for a single day.")
    days = models.DecimalField(max_digits=5, decimal_places=1, editable=False)
    reason = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["-starts_on", "-created_at"]
        indexes = [models.Index(fields=["employee_id", "starts_on"])]

    def __str__(self):
        return f"{self.leave_type} for {self.employee_name}, {self.starts_on:%d %b %Y}"

    def get_absolute_url(self):
        return reverse("leave:request", args=[self.pk])

    def clean(self):
        if self.starts_on and self.ends_on:
            if self.ends_on < self.starts_on:
                raise ValidationError({"ends_on": "The last day can't be before the first."})
            if self.half_day and self.ends_on != self.starts_on:
                raise ValidationError({"half_day": "A half day is for a single day only."})

    @property
    def is_live(self) -> bool:
        return self.status in self.LIVE


class TimeAway(BaseModel):
    """Approved leave without its kind or reason: who's off when. A database
    view over LeaveRequest (migration 0002), so in team mode everyone with
    `request_leave` sees who's away while only approvers, managers and the
    person themselves read the requests (leave.db_access)."""

    employee_id = models.UUIDField()
    employee_name = models.CharField(max_length=200)
    starts_on = models.DateField()
    ends_on = models.DateField()
    half_day = models.BooleanField(default=False)

    class Meta:
        managed = False
        db_table = "leave_timeaway"
        ordering = ["starts_on", "employee_name"]

    def __str__(self):
        return f"{self.employee_name}, {self.starts_on:%d %b %Y}"
