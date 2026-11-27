from django.urls import path

from modules.reports import views

app_name = "reports"

urlpatterns = [
    path("", views.index, name="index"),
    path("<slug:section>.csv", views.export, name="export"),
]
