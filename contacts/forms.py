from django import forms

from contacts.models import Contact
from core.hooks import ExtraFieldsMixin


class ContactForm(ExtraFieldsMixin, forms.ModelForm):
    extra_fields_key = "contacts.contact"

    class Meta:
        model = Contact
        fields = [
            "kind",
            "name",
            "company",
            "email",
            "phone",
            "is_customer",
            "is_vendor",
            "is_lead",
            "address_line1",
            "address_line2",
            "city",
            "region",
            "postal_code",
            "country",
            "notes",
        ]
        widgets = {"kind": forms.RadioSelect, "notes": forms.Textarea(attrs={"rows": 4})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        companies = Contact.objects.filter(kind=Contact.Kind.COMPANY)
        if self.instance.pk:
            companies = companies.exclude(pk=self.instance.pk)
        self.fields["company"].queryset = companies
        self.fields["company"].help_text = "For people: the company they work at."

    def clean_country(self):
        return self.cleaned_data["country"].strip().upper()
