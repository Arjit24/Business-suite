from django import forms

from core.hooks import ExtraFieldsMixin
from core.models import BusinessProfile
from core.uploads import check_image
from core.validators import timezone_names


class BusinessProfileForm(ExtraFieldsMixin, forms.ModelForm):
    extra_fields_key = "core.businessprofile"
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

    # Orvel account (core.orvel_account), optional: the Owner's member number,
    # when this install checks accounts. Enrolled with the server on "Finish".
    member_number = forms.CharField(
        label="Your member number",
        max_length=40,
        required=False,
        help_text="Starts with M. Orvel shows it once, with your business number, when you "
        "create the account. Leave this empty to set up without an account.",
    )

    ACCOUNT_FIELDS = ("username", "first_name", "email", "password1", "password2")

    def __init__(self, *args, with_account=True, with_orvel=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.with_account = with_account
        if not (with_account and with_orvel):
            del self.fields["member_number"]
        else:
            self.fields["member_number"].widget.attrs.update(
                autocomplete="off",
                spellcheck="false",
                autocapitalize="characters",
                **{"class": "mono"},
            )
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

    def clean_member_number(self):
        from core import orvel_account

        number = self.cleaned_data["member_number"]
        if not number:
            return ""  # set up without a link: local-only
        try:
            return orvel_account.normalize_number(number)
        except orvel_account.AccountError as problem:
            raise forms.ValidationError(str(problem)) from problem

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


class AuditFilterForm(forms.Form):
    """Filters for the audit log page. Choices come from the entries themselves."""

    user = forms.ChoiceField(required=False, label="Who")
    object_type = forms.ChoiceField(required=False, label="What")
    date_from = forms.DateField(
        required=False, label="From", widget=forms.DateInput(attrs={"type": "date"})
    )
    date_to = forms.DateField(
        required=False, label="To", widget=forms.DateInput(attrs={"type": "date"})
    )

    def __init__(self, *args, **kwargs):
        from core.models import AuditEntry

        super().__init__(*args, **kwargs)
        entries = AuditEntry.objects.order_by()
        users = entries.exclude(actor_label="").values_list("actor_label", flat=True).distinct()
        types = entries.exclude(object_type="").values_list("object_type", flat=True).distinct()
        self.fields["user"].choices = [
            ("", "Anyone"),
            ("-", "System"),
            *((u, u) for u in sorted(users)),
        ]
        self.fields["object_type"].choices = [("", "Anything"), *((t, t) for t in sorted(types))]

    def filter(self, entries):
        if not self.is_valid():
            return entries
        data = self.cleaned_data
        if data["user"] == "-":
            entries = entries.filter(actor_label="")
        elif data["user"]:
            entries = entries.filter(actor_label=data["user"])
        if data["object_type"]:
            entries = entries.filter(object_type=data["object_type"])
        if data["date_from"]:
            entries = entries.filter(created_at__date__gte=data["date_from"])
        if data["date_to"]:
            entries = entries.filter(created_at__date__lte=data["date_to"])
        return entries


# --- accounts ---------------------------------------------------------------------------

ROLE_CHOICES = [("owner", "Owner"), ("manager", "Manager"), ("staff", "Staff")]


class UserForm(forms.Form):
    """Add someone, or change their details (Owners, on the Users page)."""

    username = forms.CharField(
        max_length=150, help_text="What they type to sign in. Letters, digits and . _ - @"
    )
    first_name = forms.CharField(max_length=150, required=False)
    last_name = forms.CharField(max_length=150, required=False)
    email = forms.EmailField(
        required=False, help_text="Optional. Needed to email them a password reset link."
    )
    role = forms.ChoiceField(
        choices=ROLE_CHOICES,
        initial="staff",
        help_text="Owners run everything; Managers see all records; Staff do day-to-day work.",
    )
    is_active = forms.BooleanField(
        label="can sign in",
        required=False,
        initial=True,
        help_text="Off keeps their records but stops them signing in.",
    )

    def __init__(self, *args, editing=False, **kwargs):
        super().__init__(*args, **kwargs)
        if editing:
            self.fields["username"].disabled = True
        else:
            del self.fields["is_active"]

    def clean_member_number(self):
        from core import orvel_account

        try:
            return orvel_account.normalize_number(self.cleaned_data["member_number"])
        except orvel_account.AccountError as problem:
            raise forms.ValidationError(str(problem)) from problem

    def clean_username(self):
        from django.contrib.auth.validators import UnicodeUsernameValidator

        value = self.cleaned_data["username"].strip()
        UnicodeUsernameValidator()(value)
        return value


class ForgotPasswordForm(forms.Form):
    identifier = forms.CharField(label="Username or email address", max_length=254)


class RecoverForm(forms.Form):
    username = forms.CharField(max_length=150)
    key = forms.CharField(
        label="Recovery key",
        max_length=40,
        help_text="The key you saved at setup, like ABCD-EFGH-JKMN-PQRS-TUVW.",
    )
    new_password1 = forms.CharField(label="New password", widget=forms.PasswordInput)
    new_password2 = forms.CharField(label="New password again", widget=forms.PasswordInput)

    def clean(self):
        data = super().clean()
        if data.get("new_password1") != data.get("new_password2"):
            self.add_error("new_password2", "The two passwords don't match.")
        return data


class UnlockForm(forms.Form):
    password = forms.CharField(
        widget=forms.PasswordInput(attrs={"autocomplete": "current-password", "autofocus": True}),
        help_text="Your password, or one you used before it was reset.",
    )


class LogoForm(forms.Form):
    """The business's logo (core.logo checks and redraws it)."""

    logo = forms.FileField(
        label="Logo",
        help_text="A PNG, JPEG or WebP picture, up to 2 MB. A square or wide logo on a "
        "transparent or white background looks best.",
        widget=forms.FileInput(attrs={"accept": "image/png,image/jpeg,image/webp"}),
    )

    def clean_logo(self):
        from core import logo

        upload = self.cleaned_data["logo"]
        check_image(upload, what="The logo", max_bytes=logo.MAX_UPLOAD_BYTES)
        return upload
