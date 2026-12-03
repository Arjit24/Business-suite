from django import forms
from django.contrib.auth import get_user_model

from core.models import AddressFields
from modules.people import services
from modules.people.models import PRIVATE_FIELDS, Department, Document, Employee

DATE = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")


WORK_FIELDS = ("name", "job_title", "department", "manager", "work_email", "work_phone", "user")
ADDRESS = ("address_line1", "address_line2", "city", "region", "postal_code", "country")


def private_form_fields() -> dict:
    """The encrypted details (PRIVATE_FIELDS) as plain form fields: they're
    saved through services.save_private, not on the model."""
    fields = {name: AddressFields._meta.get_field(name).formfield() for name in ADDRESS}
    fields.update(
        personal_email=forms.EmailField(required=False),
        personal_phone=forms.CharField(max_length=50, required=False),
        birthday=forms.DateField(required=False, widget=DATE),
        emergency_name=forms.CharField(label="Emergency contact", max_length=200, required=False),
        emergency_phone=forms.CharField(label="Emergency phone", max_length=50, required=False),
        notes=forms.CharField(
            required=False,
            widget=forms.Textarea(attrs={"rows": 3}),
            help_text="Only Managers see notes.",
        ),
    )
    return {name: fields[name] for name in PRIVATE_ORDER}


PRIVATE_ORDER = (
    "personal_email",
    "personal_phone",
    "birthday",
    *ADDRESS,
    "emergency_name",
    "emergency_phone",
    "notes",
)


class EmployeeForm(forms.ModelForm):
    """Work details on the model; private details as extra fields, filled from
    `private` (services.private_details) and left out when that's locked."""

    class Meta:
        model = Employee
        fields = [*WORK_FIELDS, "employment", "starts_on", "ends_on"]
        widgets = {"starts_on": DATE, "ends_on": DATE}

    def __init__(self, *args, private=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.private_locked = private is None
        if not self.private_locked:
            for name, field in private_form_fields().items():
                field.initial = private.get(name)
                self.fields[name] = field
        others = services.employees()
        if not self.instance._state.adding:
            others = others.exclude(pk=self.instance.pk)
            if self.instance.manager_id:  # keep a manager who has since left
                others = others | Employee.objects.filter(pk=self.instance.manager_id)
        self.fields["manager"].queryset = others.distinct()
        # Accounts not yet linked to someone else.
        taken = Employee.objects.exclude(pk=self.instance.pk).exclude(user=None)
        self.fields["user"].queryset = (
            get_user_model().objects.filter(is_active=True).exclude(pk__in=taken.values("user"))
        )

    def work_fields(self):
        return [self[name] for name in WORK_FIELDS]

    def private_fields(self):
        return [field for field in self if field.name not in WORK_FIELDS]

    def private_values(self) -> dict | None:
        """The private details typed in, or None when they were locked."""
        if self.private_locked:
            return None
        return {name: self.cleaned_data.get(name) for name in PRIVATE_FIELDS}

    def save(self, commit=False):
        return super().save(commit=False)


class DocumentForm(forms.ModelForm):
    class Meta:
        model = Document
        fields = ["title", "kind", "file", "expires_on"]
        widgets = {"expires_on": DATE}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["file"].widget.attrs["accept"] = "image/*,application/pdf"

    def clean_file(self):
        upload = self.cleaned_data.get("file")
        if upload and hasattr(upload, "content_type"):
            services.check_document(upload)
        return upload


class DepartmentForm(forms.ModelForm):
    class Meta:
        model = Department
        fields = ["name"]
