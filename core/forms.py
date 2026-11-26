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


class SetupForm(forms.Form):
    """First run: the business, and the Owner account if there isn't one yet."""

    business_name = forms.CharField(max_length=200)
    currency = forms.CharField(
        max_length=3, help_text="Three-letter ISO 4217 code, like EUR, INR or JPY."
    )
    timezone = forms.ChoiceField(choices=())

    username = forms.CharField(max_length=150, help_text="You'll use this to sign in.")
    first_name = forms.CharField(max_length=150, required=False, label="Your name")
    email = forms.EmailField(required=False, help_text="Optional.")
    password1 = forms.CharField(
        label="Password",
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )
    password2 = forms.CharField(
        label="Password again",
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )

    ACCOUNT_FIELDS = ("username", "first_name", "email", "password1", "password2")

    def __init__(self, *args, with_account=True, **kwargs):
        super().__init__(*args, **kwargs)
        self.with_account = with_account
        self.fields["timezone"].choices = [(tz, tz) for tz in timezone_names()]
        self.fields["currency"].widget.attrs["autocapitalize"] = "characters"
        self.fields["username"].widget.attrs.update(autocapitalize="none", autocomplete="username")
        if not with_account:
            for name in self.ACCOUNT_FIELDS:
                del self.fields[name]

    def clean_currency(self):
        from core.validators import validate_currency_code

        value = self.cleaned_data["currency"].strip().upper()
        validate_currency_code(value)
        return value

    def clean_username(self):
        from django.contrib.auth.validators import UnicodeUsernameValidator

        from core.models import User

        value = self.cleaned_data["username"].strip()
        UnicodeUsernameValidator()(value)
        if User.objects.filter(username__iexact=value).exists():
            raise forms.ValidationError("That username is taken.")
        return value

    def clean(self):
        from django.contrib.auth import password_validation

        from core.models import User

        data = super().clean()
        if not self.with_account:
            return data
        p1, p2 = data.get("password1"), data.get("password2")
        if p1 and p2 and p1 != p2:
            self.add_error("password2", "The two passwords don't match.")
        elif p1:
            candidate = User(username=data.get("username", ""), email=data.get("email", ""))
            try:
                password_validation.validate_password(p1, candidate)
            except forms.ValidationError as error:
                self.add_error("password1", error)
        return data
