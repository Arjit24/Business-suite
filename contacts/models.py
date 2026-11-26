"""Contacts: the people and companies a business deals with.

Other modules must not import this file. They use `contacts.services`.
"""

from django.core.exceptions import ValidationError
from django.db import models
from django.urls import reverse

from core.models import AddressFields, Audited, BaseModel


class Contact(Audited, AddressFields, BaseModel):
    class Kind(models.TextChoices):
        PERSON = "person", "Person"
        COMPANY = "company", "Company"

    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.PERSON)
    name = models.CharField(max_length=200)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=50, blank=True)
    company = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,  # contacts.services.delete_contact detaches people first
        null=True,
        blank=True,
        related_name="people",
        limit_choices_to={"kind": "company"},
        help_text="The company this person works at.",
    )
    is_customer = models.BooleanField("customer", default=False)
    is_vendor = models.BooleanField("vendor", default=False)
    is_lead = models.BooleanField("lead", default=False)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["name"]
        indexes = [models.Index(fields=["name"])]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(kind="person") | models.Q(company__isnull=True),
                name="contacts_contact_only_people_have_company",
                violation_error_message="Only a person can belong to a company.",
            ),
        ]

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("contacts:detail", args=[self.pk])

    @property
    def roles(self) -> list[str]:
        """Labels for the flags that are set, e.g. ["Customer", "Lead"]."""
        flags = (("is_customer", "Customer"), ("is_vendor", "Vendor"), ("is_lead", "Lead"))
        return [label for field, label in flags if getattr(self, field)]

    def clean(self):
        super().clean()
        errors = {}
        if self.company_id is not None:
            if self.kind == self.Kind.COMPANY:
                errors["company"] = "A company can't belong to another company."
            elif self.company_id == self.pk:
                errors["company"] = "A contact can't belong to itself."
            elif self.company.kind != self.Kind.COMPANY:
                errors["company"] = "Choose a company, not a person."
        # A company that has people can't turn into a person.
        if self.kind == self.Kind.PERSON and not self._state.adding and self.people.exists():
            errors["kind"] = "People are linked to this company. Unlink them first."
        if errors:
            raise ValidationError(errors)
