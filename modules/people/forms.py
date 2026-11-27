from django import forms
from django.contrib.auth import get_user_model

from modules.people import services
from modules.people.models import Department, Document, Employee

DATE = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")


WORK_FIELDS = ("name", "job_title", "department", "manager", "work_email", "work_phone", "user")


class EmployeeForm(forms.ModelForm):
    class Meta:
        model = Employee
        fields = [
            "name",
            "job_title",
            "department",
            "manager",
            "work_email",
            "work_phone",
            "user",
            "employment",
            "starts_on",
            "ends_on",
            "personal_email",
            "personal_phone",
            "birthday",
            "address_line1",
            "address_line2",
            "city",
            "region",
            "postal_code",
            "country",
            "emergency_name",
            "emergency_phone",
            "notes",
        ]
        widgets = {
            "starts_on": DATE,
            "ends_on": DATE,
            "birthday": DATE,
            "notes": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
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
