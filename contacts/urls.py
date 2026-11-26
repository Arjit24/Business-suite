from django.urls import path

from core.views import module_placeholder

app_name = "contacts"

# Placeholder until the module is built (Phase 1+).
urlpatterns = [
    path("", module_placeholder, {"key": "contacts"}, name="index"),
]
