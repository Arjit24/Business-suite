from decimal import Decimal

from django import forms

from contacts import services as contacts
from modules.orders import services
from modules.orders.models import Document, NumberSequence, Payment, RecurringInvoice, TaxRate

DATE = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")


class DocumentForm(forms.ModelForm):
    taxes = forms.MultipleChoiceField(
        required=False, widget=forms.CheckboxSelectMultiple, label="Taxes"
    )

    class Meta:
        model = Document
        fields = ["contact", "issue_date", "due_date", "reference", "terms", "notes"]
        widgets = {
            "issue_date": DATE,
            "due_date": DATE,
            "terms": forms.Textarea(attrs={"rows": 2}),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, kind, **kwargs):
        super().__init__(*args, **kwargs)
        self.kind = kind
        role = "vendor" if kind in services.PURCHASE_KINDS else ""
        people = contacts.search_contacts(role=role).order_by("name")
        if self.instance.pk:  # keep the current contact even if it lost its role
            people = people | contacts.search_contacts().filter(pk=self.instance.contact_id)
        self.fields["contact"].queryset = people.distinct()
        self.fields["contact"].label = "Supplier" if role else "Customer"
        self.fields["due_date"].label = "Valid until" if kind == services.Kind.QUOTE else "Due date"
        self.fields["reference"].help_text = (
            "The supplier's reference or invoice number."
            if role
            else "The customer's order number."
        )
        # Tax choices: every active rate, plus taxes already on this document
        # whose rate has since been switched off or deleted.
        self._choices = {f"rate:{r.pk}": r for r in services.active_tax_rates()}
        if self.instance.pk:
            for tax in self.instance.taxes.all():
                if tax.tax_rate_id and f"rate:{tax.tax_rate_id}" in self._choices:
                    continue
                self._choices[f"kept:{tax.pk}"] = tax
            initial = [
                f"rate:{t.tax_rate_id}"
                if f"rate:{t.tax_rate_id}" in self._choices
                else f"kept:{t.pk}"
                for t in self.instance.taxes.all()
            ]
        else:
            initial = [f"rate:{r.pk}" for r in services.default_tax_rates()]
        self.fields["taxes"].choices = [
            (key, f"{rate.name} ({rate.rate.normalize():f}%)")
            for key, rate in self._choices.items()
        ]
        self.fields["taxes"].initial = initial

    def selected_taxes(self):
        return [self._choices[key] for key in self.cleaned_data.get("taxes", [])]

    def clean(self):
        data = super().clean()
        issued, due = data.get("issue_date"), data.get("due_date")
        if issued and due and due < issued:
            self.add_error("due_date", "This is before the document's date.")
        return data


class LineForm(forms.Form):
    product = forms.ChoiceField(required=False)
    description = forms.CharField(max_length=255, required=False)
    quantity = forms.DecimalField(
        required=False, min_value=Decimal("0.001"), max_digits=14, decimal_places=3
    )
    unit_price = forms.DecimalField(
        required=False,
        min_value=Decimal("0"),
        max_digits=14,
        decimal_places=2,
        help_text="Empty: the product's price.",
    )
    discount_percent = forms.DecimalField(
        required=False,
        min_value=Decimal("0"),
        max_value=Decimal("100"),
        max_digits=5,
        decimal_places=2,
        label="Discount %",
    )

    def __init__(self, *args, product_choices=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].choices = [("", "—")] + list(product_choices)
        self.fields["product"].widget.attrs["class"] = "line-product"
        self.fields["description"].widget.attrs["class"] = "line-description"
        for name in ("quantity", "unit_price", "discount_percent"):
            self.fields[name].widget.attrs["class"] = "line-number"

    @property
    def is_blank(self):
        data = self.cleaned_data
        return not (data.get("product") or (data.get("description") or "").strip())

    def clean(self):
        data = super().clean()
        if self.errors or self.is_blank or data.get("DELETE"):
            return data
        if data.get("quantity") is None:
            data["quantity"] = Decimal("1")
        return data

    def as_line(self) -> dict:
        data = self.cleaned_data
        return {
            "product_id": data.get("product") or None,
            "description": (data.get("description") or "").strip(),
            "quantity": data.get("quantity") or Decimal("1"),
            "unit_price": data.get("unit_price"),
            "discount_percent": data.get("discount_percent") or Decimal("0"),
        }


class BaseLineFormSet(forms.BaseFormSet):
    def __init__(self, *args, product_choices=(), **kwargs):
        self.product_choices = product_choices
        super().__init__(*args, **kwargs)

    def get_form_kwargs(self, index):
        return {"product_choices": self.product_choices}

    @property
    def empty_form(self):
        form = self.form(
            auto_id=self.auto_id,
            prefix=self.add_prefix("__prefix__"),
            empty_permitted=True,
            use_required_attribute=False,
            product_choices=self.product_choices,
        )
        self.add_fields(form, None)
        return form

    def lines(self) -> list[dict]:
        return [
            form.as_line()
            for form in self.forms
            if form.cleaned_data and not form.cleaned_data.get("DELETE") and not form.is_blank
        ]

    def clean(self):
        if any(self.errors):
            return
        if not self.lines():
            raise forms.ValidationError("Add at least one line.")


LineFormSet = forms.formset_factory(LineForm, formset=BaseLineFormSet, extra=0, can_delete=True)


def line_initial(document) -> list[dict]:
    return [
        {
            "product": str(line.product_id) if line.product_id else "",
            "description": line.description,
            "quantity": line.quantity.normalize(),
            "unit_price": line.unit_price,
            "discount_percent": line.discount_percent.normalize() or None,
        }
        for line in document.lines.all()
    ]


class PaymentForm(forms.ModelForm):
    class Meta:
        model = Payment
        fields = ["date", "amount", "method", "reference", "note"]
        widgets = {"date": DATE}


class TaxRateForm(forms.ModelForm):
    class Meta:
        model = TaxRate
        fields = ["name", "rate", "is_default", "is_active", "sort_order"]


class NumberSequenceForm(forms.ModelForm):
    class Meta:
        model = NumberSequence
        fields = ["prefix", "next_number", "padding"]


NumberSequenceFormSet = forms.modelformset_factory(NumberSequence, form=NumberSequenceForm, extra=0)


class RecurringForm(forms.ModelForm):
    class Meta:
        model = RecurringInvoice
        fields = ["interval", "every", "starts_on", "ends_on", "then"]
        widgets = {
            "starts_on": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "ends_on": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "then": forms.RadioSelect,
        }
        help_texts = {"ends_on": "Leave empty to keep going until you stop it."}
