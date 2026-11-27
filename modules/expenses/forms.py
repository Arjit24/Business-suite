from django import forms

from contacts import services as contacts
from modules.expenses import services
from modules.expenses.models import Category, Expense

DATE = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")


class ExpenseForm(forms.ModelForm):
    class Meta:
        model = Expense
        fields = [
            "date",
            "category",
            "description",
            "amount",
            "tax_amount",
            "method",
            "vendor",
            "reference",
            "receipt",
            "billable",
            "customer",
            "note",
        ]
        widgets = {"date": DATE, "note": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        current = self.instance.category_id if self.instance.pk else None
        found = services.categories(active_only=True)
        if current:
            found = found | Category.objects.filter(pk=current)
        self.fields["category"].queryset = found.distinct()
        self.fields["vendor"].queryset = contacts.search_contacts().order_by("name")
        self.fields["vendor"].help_text = "Optional: the shop or supplier."
        self.fields["customer"].queryset = contacts.customers().order_by("name")
        self.fields["customer"].help_text = "If you charge it to a customer."
        self.fields["receipt"].widget.attrs["accept"] = "image/*,application/pdf"

    def clean_receipt(self):
        receipt = self.cleaned_data.get("receipt")
        if receipt and hasattr(receipt, "content_type"):  # a new upload
            services.check_receipt(receipt)
        return receipt


class CategoryForm(forms.ModelForm):
    class Meta:
        model = Category
        fields = ["name", "position", "is_active"]
