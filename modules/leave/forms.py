from django import forms

from modules.leave import services
from modules.leave.models import Holiday, LeaveSettings, LeaveType
from modules.people import services as people

DATE = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")
WEEKDAYS = [
    (0, "Monday"),
    (1, "Tuesday"),
    (2, "Wednesday"),
    (3, "Thursday"),
    (4, "Friday"),
    (5, "Saturday"),
    (6, "Sunday"),
]


class RequestForm(forms.Form):
    employee = forms.ChoiceField(label="Who")
    leave_type = forms.ModelChoiceField(label="Kind of leave", queryset=LeaveType.objects.none())
    starts_on = forms.DateField(label="From", widget=DATE)
    ends_on = forms.DateField(label="To", widget=DATE, help_text="The last day off.")
    half_day = forms.BooleanField(required=False, help_text="Only for a single day.")
    reason = forms.CharField(
        required=False, max_length=2000, widget=forms.Textarea(attrs={"rows": 2})
    )

    def __init__(self, *args, employees=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employee"].choices = [(str(e.pk), e.name) for e in employees]
        if len(employees) == 1:
            self.fields["employee"].widget = forms.HiddenInput()
            self.initial.setdefault("employee", str(employees[0].pk))
        self.fields["leave_type"].queryset = services.leave_types(active_only=True)

    def clean(self):
        data = super().clean()
        start, end = data.get("starts_on"), data.get("ends_on")
        if start and end and end < start:
            self.add_error("ends_on", "The last day can't be before the first.")
        if data.get("half_day") and start and end and start != end:
            self.add_error("half_day", "A half day is for a single day only.")
        return data


class DecideForm(forms.Form):
    note = forms.CharField(required=False, max_length=200)


class LeaveTypeForm(forms.ModelForm):
    class Meta:
        model = LeaveType
        fields = ["name", "allowance", "paid", "needs_approval", "is_active", "position"]


class HolidayForm(forms.ModelForm):
    class Meta:
        model = Holiday
        fields = ["date", "name"]
        widgets = {"date": DATE}


class SettingsForm(forms.ModelForm):
    days = forms.TypedMultipleChoiceField(
        label="Working days",
        choices=WEEKDAYS,
        coerce=int,
        widget=forms.CheckboxSelectMultiple,
        help_text="Leave counts only these days (and never public holidays).",
    )

    class Meta:
        model = LeaveSettings
        fields = ["days", "year_starts"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial["days"] = sorted(self.instance.weekdays)

    def save(self, commit=True):
        self.instance.working_days = ",".join(str(d) for d in sorted(self.cleaned_data["days"]))
        return super().save(commit=commit)


class AdjustmentForm(forms.Form):
    employee = forms.ChoiceField(label="Who")
    leave_type = forms.ModelChoiceField(label="Kind of leave", queryset=LeaveType.objects.none())
    days = forms.DecimalField(
        max_digits=5,
        decimal_places=1,
        help_text="Days to add, or negative to take off.",
    )
    reason = forms.CharField(max_length=200, help_text="For example: carried over from last year.")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employee"].choices = [(str(e.pk), e.name) for e in people.employees()]
        self.fields["leave_type"].queryset = LeaveType.objects.filter(
            is_active=True, allowance__isnull=False
        )
