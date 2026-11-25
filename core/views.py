from django.contrib.auth import views as auth_views
from django.shortcuts import render


def home(request):
    # Placeholder start page; step 10 adds the real layout and dashboard.
    return render(request, "core/home.html")


class LoginView(auth_views.LoginView):
    template_name = "registration/login.html"
    redirect_authenticated_user = True
