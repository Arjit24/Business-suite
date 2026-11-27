from django.urls import path

from plugins.india_gst import views

app_name = "india_gst"

urlpatterns = [path("", views.settings_page, name="index")]
