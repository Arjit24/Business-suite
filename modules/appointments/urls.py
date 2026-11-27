from django.urls import path

from modules.appointments import public, views

app_name = "appointments"

urlpatterns = [
    path("", views.calendar, name="index"),
    path("new/", views.appointment_edit, name="create"),
    path("services/", views.service_list, name="services"),
    path("services/new/", views.service_edit, name="service_create"),
    path("services/<uuid:pk>/", views.service_edit, name="service_edit"),
    path("services/<uuid:pk>/delete/", views.service_delete, name="service_delete"),
    path("hours/", views.hours, name="hours"),
    path("hours/<uuid:pk>/delete/", views.hours_delete, name="hours_delete"),
    path("time-off/new/", views.time_off_create, name="time_off_create"),
    path("time-off/<uuid:pk>/delete/", views.time_off_delete, name="time_off_delete"),
    path("settings/", views.booking_settings, name="settings"),
    path("<uuid:pk>/", views.appointment_detail, name="appointment"),
    path("<uuid:pk>/edit/", views.appointment_edit, name="edit"),
    path("<uuid:pk>/status/", views.appointment_status, name="status"),
    path("<uuid:pk>/delete/", views.appointment_delete, name="delete"),
    path("<uuid:pk>/invoice/", views.appointment_invoice, name="invoice"),
    # Public: the booking page for customers (no sign-in; see PUBLIC_URL_NAMES).
    path("book/", public.book, name="book"),
    path("book/<uuid:pk>/", public.book_service, name="book_service"),
    path("booking/<str:token>/", public.booking, name="booking"),
    path("booking/<str:token>/cancel/", public.booking_cancel, name="booking_cancel"),
]
