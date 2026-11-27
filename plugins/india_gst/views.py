from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import permission_required
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from core import modules
from plugins.india_gst import gstin
from plugins.india_gst.models import GstBusiness
from plugins.india_gst.services import STANDARD_RATES, GstinField, _state_field


class BusinessForm(forms.Form):
    gstin = GstinField()
    state = _state_field("Where the business is registered. Taken from the GSTIN if empty.")


@permission_required("india_gst.manage_gst", raise_exception=True)
@require_http_methods(["GET", "POST"])
def settings_page(request):
    business = GstBusiness.get()
    form = BusinessForm(
        request.POST if request.POST.get("action") == "save" else None,
        initial={"gstin": business.gstin, "state": business.state},
    )
    if request.method == "POST":
        if request.POST.get("action") == "rates":
            from modules.orders import services as orders

            made = [
                orders.ensure_tax_rate(f"GST {rate.normalize():f}%", rate)
                for rate in STANDARD_RATES
            ]
            added = sum(1 for _, created in made if created)
            messages.success(request, f"{added} GST rate{'s' if added != 1 else ''} added.")
            return redirect("india_gst:index")
        if form.is_valid():
            business.gstin = form.cleaned_data["gstin"]
            business.state = form.cleaned_data["state"] or gstin.state_of(business.gstin)
            business.save()
            messages.success(request, "GST registration saved.")
            return redirect("india_gst:index")
    return render(
        request,
        "india_gst/settings.html",
        {
            "form": form,
            "business": business,
            "orders_on": modules.is_enabled("orders"),
            "rates": STANDARD_RATES,
        },
    )
