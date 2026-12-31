from decimal import Decimal

from django import forms
from django.utils.functional import cached_property

from contacts import services as contacts
from modules.orders import services
from modules.orders import taxes as line_taxes
from modules.orders.models import (
    Document,
    NumberSequence,
    Payment,
    RecurringInvoice,
    TaxRate,
    rate_label,
)

DATE = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")


class DocumentForm(forms.ModelForm):
    taxes = forms.MultipleChoiceField(
        required=False, widget=forms.CheckboxSelectMultiple, label="Taxes"
    )

    class Meta:
        model = Document
        fields = ["contact", "issue_date", "due_date", "reference", "terms", "notes", "restock"]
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
        if kind == services.Kind.CREDIT_NOTE:  # the invoice decides who it's for
            for name in ("contact", "due_date", "terms"):
                del self.fields[name]
            self.fields["notes"].label = "Reason"
            self.fields["notes"].help_text = "Printed on the credit note."
        self.fields["restock"].help_text = (
            "Issuing the credit note puts them back in stock. Untick this if they didn't come "
            "back, or can't be sold again."
        )
        if kind != services.Kind.CREDIT_NOTE or not services.inventory_on():
            del self.fields["restock"]
        # Tax choices: every active rate, plus taxes already on this document
        # whose rate has since been switched off or deleted.
        self.rates = list(services.active_tax_rates())
        self._choices = {f"rate:{rate.pk}": rate for rate in self.rates}
        if not self.instance._state.adding:  # a new document has its id already
            self.usual = line_taxes.most_common(list(self.instance.lines.all()))
            initial = []
            for position, tax in enumerate(self.usual):
                key = f"rate:{tax['tax_rate']}"
                if key not in self._choices:
                    key = f"kept:{position}"
                    self._choices[key] = tax
                initial.append(key)
        else:
            self.usual = line_taxes.snapshot(rate for rate in self.rates if rate.is_default)
            initial = [f"rate:{rate.pk}" for rate in self.rates if rate.is_default]
        self.fields["taxes"].choices = [
            (key, rate_label(tax["name"], tax["rate"]))
            for key, choice in self._choices.items()
            for tax in line_taxes.snapshot([choice])
        ]
        self.fields["taxes"].initial = initial
        self.fields[
            "taxes"
        ].help_text = "For every line, except where the line or its product has its own."

    def selected_taxes(self):
        return [self._choices[key] for key in self.cleaned_data.get("taxes", [])]

    def clean(self):
        data = super().clean()
        issued, due = data.get("issue_date"), data.get("due_date")
        if issued and due and due < issued:
            self.add_error("due_date", "This is before the document's date.")
        return data


class LineForm(forms.Form):
    """One line. `product` is the id of the product picked; `product_text` is what
    was typed to find it, which is enough on its own (a SKU or an exact name)."""

    product = forms.UUIDField(required=False, widget=forms.HiddenInput)
    product_text = forms.CharField(max_length=300, required=False, label="Product")
    from_line = forms.UUIDField(required=False, widget=forms.HiddenInput)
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
    tax = forms.ChoiceField(required=False)

    def __init__(self, *args, tax_choices=None, labels=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.tax_choices = tax_choices or line_taxes.line_choices([])
        self.labels = labels or {}
        self.fields["tax"].choices = [(k, label) for k, (label, _) in self.tax_choices.items()]
        self.fields["tax"].widget.attrs.update({"class": "line-tax", "aria-label": "Tax"})
        self.fields["product"].widget.attrs["data-product-id"] = ""
        self.fields["product_text"].widget.attrs.update(
            {
                "class": "line-product",
                "data-product-search": "",
                "placeholder": "Search or scan",
                "autocomplete": "off",
                "aria-label": "Product",
            }
        )
        self.fields["description"].widget.attrs.update(
            {"class": "line-description", "aria-label": "Description"}
        )
        for name in ("quantity", "unit_price", "discount_percent"):
            self.fields[name].widget.attrs["class"] = "line-number"

    @property
    def is_blank(self):
        data = self.cleaned_data
        return not (
            data.get("product")
            or (data.get("product_text") or "").strip()
            or (data.get("description") or "").strip()
        )

    def clean(self):
        data = super().clean()
        if self.errors or self.is_blank or data.get("DELETE"):
            return data
        if data.get("quantity") is None:
            data["quantity"] = Decimal("1")
        self._find_product(data)
        return data

    def _find_product(self, data):
        """Go by what was typed when it isn't the product picked (or nothing was)."""
        if self.add_prefix("product_text") not in self.data:
            return
        typed = (data.get("product_text") or "").strip()
        picked = data.get("product")
        if picked and typed and self.labels.get(str(picked)) == typed:
            return
        data["product"] = services.find_product(typed) if typed else None
        if typed and data["product"] is None:
            self.add_error(
                "product_text",
                "No product matches. Pick one from the list, or clear this and describe the line.",
            )

    def as_line(self) -> dict:
        data = self.cleaned_data
        return {
            "product_id": data.get("product") or None,
            "description": (data.get("description") or "").strip(),
            "quantity": data.get("quantity") or Decimal("1"),
            "unit_price": data.get("unit_price"),
            "discount_percent": data.get("discount_percent") or Decimal("0"),
            "taxes": self.tax_choices[data.get("tax") or line_taxes.USUAL][1],
            "tax": data.get("tax") or line_taxes.USUAL,
            "from_line": data.get("from_line"),
        }


class BaseLineFormSet(forms.BaseFormSet):
    def __init__(self, *args, tax_choices=None, **kwargs):
        self.tax_choices = tax_choices
        super().__init__(*args, **kwargs)

    @cached_property
    def labels(self) -> dict:
        """The labels of the products already picked, in one query."""
        if not self.is_bound:
            return {}
        names = (self.add_prefix(i) + "-product" for i in range(self.total_form_count()))
        return services.product_labels(
            {pk for name in names if (pk := services.as_uuid(self.data.get(name)))}
        )

    def get_form_kwargs(self, index):
        labels = self.labels if index is not None else {}
        return {"tax_choices": self.tax_choices, "labels": labels}

    @property
    def empty_form(self):
        form = self.form(
            auto_id=self.auto_id,
            prefix=self.add_prefix("__prefix__"),
            empty_permitted=True,
            use_required_attribute=False,
            **self.get_form_kwargs(None),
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


def line_initial(document, choices, document_taxes) -> list[dict]:
    lines = list(document.lines.all())
    ids = [line.product_id for line in lines]
    labels, usual = services.product_labels(ids), line_taxes.usual(ids)
    return [
        {
            "product": str(line.product_id) if line.product_id else "",
            "product_text": labels.get(str(line.product_id), ""),
            "from_line": line.from_line,
            "tax": line_taxes.line_choice(line, choices, document_taxes, usual),
            "description": line.description,
            "quantity": line.quantity.normalize(),
            "unit_price": line.unit_price,
            "discount_percent": line.discount_percent.normalize() or None,
        }
        for line in lines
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
