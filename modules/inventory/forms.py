from decimal import Decimal

from django import forms

from core.hooks import ExtraFieldsMixin
from modules.inventory import services
from modules.inventory.models import Product, StockLocation

MAX_IMAGE_BYTES = 5 * 1024 * 1024


class ProductForm(ExtraFieldsMixin, forms.ModelForm):
    extra_fields_key = "inventory.product"

    class Meta:
        model = Product
        fields = [
            "sku",
            "name",
            "alt_code",
            "category",
            "description",
            "unit",
            "sale_price",
            "cost_price",
            "track_stock",
            "reorder_level",
            "min_order_qty",
            "image",
            "is_active",
        ]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
            "category": forms.TextInput(attrs={"list": "categories"}),
        }

    def clean_sku(self):
        return self.cleaned_data["sku"].strip()

    def clean_image(self):
        image = self.cleaned_data.get("image")
        if image and getattr(image, "size", 0) > MAX_IMAGE_BYTES:
            raise forms.ValidationError("The picture must be 5 MB or smaller.")
        return image


class LocationForm(forms.ModelForm):
    class Meta:
        model = StockLocation
        fields = ["name", "is_active", "sort_order"]


class StockChangeForm(forms.Form):
    """Add, remove or count stock of one product at one location."""

    ADD, REMOVE, COUNT = "add", "remove", "count"
    action = forms.ChoiceField(
        choices=[
            (ADD, "Add stock (received, returned, found)"),
            (REMOVE, "Remove stock (used, damaged, lost)"),
            (COUNT, "Set to a counted amount"),
        ],
        widget=forms.RadioSelect,
        initial=ADD,
    )
    location = forms.ModelChoiceField(queryset=StockLocation.objects.none(), empty_label=None)
    quantity = forms.DecimalField(
        min_value=Decimal("0"),
        max_digits=14,
        decimal_places=3,
        help_text="For a count: the total counted.",
    )
    note = forms.CharField(max_length=255, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["location"].queryset = services.active_locations()
        self.fields["location"].initial = services.default_location()

    def clean(self):
        data = super().clean()
        if data.get("action") in (self.ADD, self.REMOVE) and data.get("quantity") == 0:
            self.add_error("quantity", "Enter more than zero.")
        return data


class TransferForm(forms.Form):
    from_location = forms.ModelChoiceField(queryset=StockLocation.objects.none(), empty_label=None)
    to_location = forms.ModelChoiceField(queryset=StockLocation.objects.none(), empty_label=None)
    quantity = forms.DecimalField(min_value=Decimal("0.001"), max_digits=14, decimal_places=3)
    note = forms.CharField(max_length=255, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ("from_location", "to_location"):
            self.fields[name].queryset = services.active_locations()

    def clean(self):
        data = super().clean()
        if data.get("from_location") and data.get("from_location") == data.get("to_location"):
            self.add_error("to_location", "Choose a different location.")
        return data
