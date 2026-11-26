from django.contrib import messages
from django.contrib.auth import views as auth_views
from django.shortcuts import redirect, render

from core.forms import BusinessProfileForm
from core.models import BusinessProfile
from core.modules import enabled_manifests, get_manifest
from core.roles import Role, role_required


def home(request):
    """Start page: the modules this user can open, plus their dashboard widgets."""
    widgets = [m for m in enabled_manifests() if m.dashboard_widget]
    return render(request, "core/home.html", {"widgets": widgets})


class LoginView(auth_views.LoginView):
    template_name = "registration/login.html"
    redirect_authenticated_user = True


@role_required(Role.OWNER)
def business_profile(request):
    """Owners edit the business name, address, currency, timezone and locale."""
    profile = BusinessProfile.get()
    form = BusinessProfileForm(request.POST or None, instance=profile)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Business profile saved.")
        return redirect("business_profile")
    return render(request, "core/business_profile.html", {"form": form})


def module_placeholder(request, key):
    """Stand-in start page for a module that has no real pages yet."""
    return render(request, "core/module_placeholder.html", {"module": get_manifest(key)})
