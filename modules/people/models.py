"""The people who work for the business: the staff directory, with private
details and documents only Managers (and the person themselves) see.

An employee may or may not sign in: `user` links the record to an account
when there is one. Other modules reach employees through `people.services`.
"""

import uuid
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator
from django.db import models
from django.db.models.functions import Lower
from django.urls import reverse
from django.utils import timezone

from core.models import AddressFields, Audited, BaseModel
from core.uploads import TYPES


def document_path(_instance, filename):
    """people/2026/11/<random>.pdf: the name can't be guessed."""
    suffix = Path(filename).suffix.lower()[:6]
    return f"people/{timezone.localdate():%Y/%m}/{uuid.uuid4().hex}{suffix}"


class Department(Audited, BaseModel):
    name = models.CharField(max_length=100)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                Lower("name"),
                name="people_department_name_unique",
                violation_error_message="There's already a department with this name.",
            )
        ]

    def __str__(self):
        return self.name


# Shown only to Managers (`manage_people`) and the person themselves; in team
# mode only `manage_people` may read these columns (people.db_access), and the
# person reads their own through a function (services.load_private).
PRIVATE_FIELDS = (
    "address_line1",
    "address_line2",
    "city",
    "region",
    "postal_code",
    "country",
    "personal_email",
    "personal_phone",
    "birthday",
    "emergency_name",
    "emergency_phone",
    "notes",
)


class Employee(Audited, AddressFields, BaseModel):
    class Employment(models.TextChoices):
        FULL_TIME = "full_time", "Full time"
        PART_TIME = "part_time", "Part time"
        CONTRACTOR = "contractor", "Contractor"
        INTERN = "intern", "Intern"

    # Work details: everyone who can see the directory sees these.
    name = models.CharField(max_length=200)
    job_title = models.CharField(max_length=100, blank=True)
    department = models.ForeignKey(
        Department, on_delete=models.SET_NULL, null=True, blank=True, related_name="employees"
    )
    manager = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reports",
        help_text="Who they report to. Their leave goes to this person to approve.",
    )
    work_email = models.EmailField(blank=True)
    work_phone = models.CharField(max_length=50, blank=True)
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="employee",
        verbose_name="sign-in account",
        help_text="If they sign in to Orvel: they can then see their own record.",
    )

    # Private: Managers and the person themselves.
    employment = models.CharField(
        max_length=12, choices=Employment.choices, default=Employment.FULL_TIME
    )
    starts_on = models.DateField("started on", null=True, blank=True)
    ends_on = models.DateField(
        "left on", null=True, blank=True, help_text="Their last day, once they leave."
    )
    personal_email = models.EmailField(blank=True)
    personal_phone = models.CharField(max_length=50, blank=True)
    birthday = models.DateField(null=True, blank=True)
    emergency_name = models.CharField("emergency contact", max_length=200, blank=True)
    emergency_phone = models.CharField("emergency phone", max_length=50, blank=True)
    notes = models.TextField(blank=True, help_text="Only Managers see notes.")

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("people:employee", args=[self.pk])

    def clean(self):
        if self.starts_on and self.ends_on and self.ends_on < self.starts_on:
            raise ValidationError({"ends_on": "They can't leave before they start."})
        if self.manager_id and self.manager_id == self.pk:
            raise ValidationError({"manager": "Someone can't report to themselves."})

    def is_current(self, day=None) -> bool:
        day = day or timezone.localdate()
        return self.ends_on is None or self.ends_on >= day


class Document(Audited, BaseModel):
    """A file kept with an employee's record: a contract, an ID, a certificate."""

    class Kind(models.TextChoices):
        CONTRACT = "contract", "Contract"
        IDENTITY = "identity", "Identity document"
        CERTIFICATE = "certificate", "Certificate"
        OTHER = "other", "Other"

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="documents")
    title = models.CharField(max_length=200)
    kind = models.CharField(max_length=12, choices=Kind.choices, default=Kind.OTHER)
    file = models.FileField(
        upload_to=document_path,
        validators=[FileExtensionValidator(TYPES)],
        help_text="A photo or PDF, up to 10 MB.",
    )
    expires_on = models.DateField(
        null=True, blank=True, help_text="For a visa, licence or certificate that runs out."
    )

    class Meta:
        ordering = ["title"]

    def __str__(self):
        return self.title

    @property
    def is_pdf(self) -> bool:
        return self.file.name.lower().endswith(".pdf")

    def expires_soon(self, days: int = 30) -> bool:
        if self.expires_on is None:
            return False
        return self.expires_on <= timezone.localdate() + timedelta(days=days)
