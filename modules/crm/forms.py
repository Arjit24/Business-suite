from django import forms
from django.contrib.auth import get_user_model

from contacts import services as contacts
from modules.crm import services
from modules.crm.models import Activity, Deal, Stage

DATE = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")
DATETIME = forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M")


def _people():
    return get_user_model().objects.filter(is_active=True).order_by("username")


class DealForm(forms.ModelForm):
    class Meta:
        model = Deal
        fields = [
            "title",
            "contact",
            "stage",
            "value",
            "expected_close",
            "owner",
            "notes",
            "lost_reason",
        ]
        widgets = {"expected_close": DATE, "notes": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["contact"].queryset = contacts.search_contacts().order_by("name")
        self.fields["stage"].queryset = services.stages()
        self.fields["owner"].queryset = _people()
        self.fields["lost_reason"].help_text = "If it was lost."


class ActivityForm(forms.ModelForm):
    class Meta:
        model = Activity
        fields = ["kind", "subject", "due_at", "assigned_to", "deal", "contact", "notes"]
        widgets = {"due_at": DATETIME, "notes": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["contact"].queryset = contacts.search_contacts().order_by("name")
        self.fields["deal"].queryset = Deal.objects.select_related("stage").order_by("title")
        self.fields["assigned_to"].queryset = _people()
        self.fields["due_at"].input_formats = ["%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M"]


class LeadForm(forms.Form):
    name = forms.CharField(max_length=200)
    kind = forms.ChoiceField(
        choices=[("person", "Person"), ("company", "Company")],
        initial="person",
        widget=forms.RadioSelect,
    )
    email = forms.EmailField(required=False)
    phone = forms.CharField(max_length=50, required=False)
    deal_title = forms.CharField(
        max_length=200,
        required=False,
        label="Deal",
        help_text="What they might buy. Leave empty to add the lead only.",
    )
    value = forms.DecimalField(required=False, min_value=0, max_digits=14, decimal_places=2)


class StageForm(forms.ModelForm):
    class Meta:
        model = Stage
        fields = ["name", "position", "probability", "outcome"]
