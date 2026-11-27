from datetime import datetime

from django import forms
from django.contrib.auth import get_user_model
from django.utils import timezone

from contacts import services as contacts
from modules.appointments import services
from modules.appointments.models import (
    Appointment,
    BookingSettings,
    OpeningHours,
    Service,
    TimeOff,
)

DATE = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")
TIME = forms.TimeInput(attrs={"type": "time", "step": 300}, format="%H:%M")


class AppointmentForm(forms.ModelForm):
    """Staff add or change an appointment. Date and time are in the business's
    timezone; staff may book any time (the page warns about clashes)."""

    date = forms.DateField(widget=DATE)
    start = forms.TimeField(label="Time", widget=TIME)
    minutes = forms.IntegerField(
        label="Length (minutes)",
        min_value=5,
        max_value=720,
        required=False,
        help_text="Leave empty for the service's usual length.",
    )

    class Meta:
        model = Appointment
        fields = ["service", "contact", "name", "email", "phone", "staff", "status", "note"]
        widgets = {"note": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, initial_start=None, **kwargs):
        super().__init__(*args, **kwargs)
        tz = services.business_tz()
        editing = not self.instance._state.adding
        current = self.instance.service_id if editing else None
        found = services.services(active_only=True)
        if current:
            found = found | Service.objects.filter(pk=current)
        self.fields["service"].queryset = found.distinct()
        self.fields["contact"].queryset = contacts.search_contacts().order_by("name")
        self.fields["contact"].help_text = "Choose a contact, or type a name below."
        self.fields["name"].required = False
        self.fields["staff"].queryset = get_user_model().objects.filter(is_active=True)
        self.fields["staff"].help_text = "Optional: who the customer will see."
        start = self.instance.starts_at if editing else initial_start
        if start:
            local = timezone.localtime(start, tz)
            self.initial.setdefault("date", local.date())
            self.initial.setdefault("start", local.time().replace(second=0, microsecond=0))
        else:
            self.initial.setdefault("date", services.today(tz))
        if editing:
            self.initial.setdefault("minutes", self.instance.minutes)
        self.order_fields(["service", "date", "start", "minutes"])

    def clean(self):
        data = super().clean()
        if data.get("date") and data.get("start"):
            data["starts_at"] = datetime.combine(
                data["date"], data["start"], tzinfo=services.business_tz()
            )
        if not data.get("contact") and not data.get("name"):
            self.add_error("name", "Choose a customer or type their name.")
        return data

    def save(self, commit=False):
        appointment = super().save(commit=False)
        appointment.starts_at = self.cleaned_data["starts_at"]
        return appointment


class ServiceForm(forms.ModelForm):
    class Meta:
        model = Service
        fields = [
            "name",
            "description",
            "duration",
            "buffer",
            "price",
            "is_public",
            "is_active",
            "position",
        ]
        widgets = {"description": forms.Textarea(attrs={"rows": 3})}


class OpeningHoursForm(forms.ModelForm):
    class Meta:
        model = OpeningHours
        fields = ["weekday", "opens", "closes"]
        widgets = {"opens": TIME, "closes": TIME}


class TimeOffForm(forms.ModelForm):
    class Meta:
        model = TimeOff
        fields = ["starts_on", "ends_on", "reason"]
        widgets = {"starts_on": DATE, "ends_on": DATE}


class BookingSettingsForm(forms.ModelForm):
    class Meta:
        model = BookingSettings
        fields = [
            "online",
            "approval",
            "capacity",
            "slot_step",
            "min_notice",
            "max_days_ahead",
            "message",
        ]
        widgets = {"message": forms.Textarea(attrs={"rows": 3})}


class BookingForm(forms.Form):
    """What a customer fills in on the public booking page."""

    slot = forms.ChoiceField(label="Time", widget=forms.RadioSelect)
    name = forms.CharField(label="Your name", max_length=200)
    email = forms.EmailField(label="Email")
    phone = forms.CharField(label="Phone", max_length=50, required=False)
    note = forms.CharField(
        label="Anything we should know?",
        max_length=2000,
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
    )
    # Left empty by people; bots that fill every field give themselves away.
    website = forms.CharField(required=False, label="Leave this empty")

    def __init__(self, *args, slots=(), **kwargs):
        super().__init__(*args, **kwargs)
        tz = services.business_tz()
        self.slots = {s.isoformat(): s for s in slots}
        self.fields["slot"].choices = [
            (key, f"{timezone.localtime(s, tz):%H:%M}") for key, s in self.slots.items()
        ]
        self.fields["name"].widget.attrs["autocomplete"] = "name"
        self.fields["email"].widget.attrs["autocomplete"] = "email"
        self.fields["phone"].widget.attrs["autocomplete"] = "tel"
        self.fields["website"].widget.attrs.update(tabindex="-1", autocomplete="off")

    def clean_website(self):
        if self.cleaned_data.get("website"):
            raise forms.ValidationError("Please leave this empty.")
        return ""

    def clean_slot(self):
        return self.slots[self.cleaned_data["slot"]]
