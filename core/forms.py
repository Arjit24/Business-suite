from django import forms

from core.models import BusinessProfile
from core.validators import timezone_names


class BusinessProfileForm(forms.ModelForm):
    timezone = forms.ChoiceField(choices=())

    class Meta:
        model = BusinessProfile
        fields = [
            "name",
            "legal_name",
            "email",
            "phone",
            "address_line1",
            "address_line2",
            "city",
            "region",
            "postal_code",
            "country",
            "currency",
            "timezone",
            "locale",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["timezone"].choices = [(tz, tz) for tz in timezone_names()]
        self.fields["currency"].required = True
        # Accept "eur" or "gb" and store the canonical capitals.
        for name in ("currency", "country"):
            self.fields[name].widget.attrs["autocapitalize"] = "characters"

    def clean_currency(self):
        return self.cleaned_data["currency"].strip().upper()

    def clean_country(self):
        return self.cleaned_data["country"].strip().upper()
