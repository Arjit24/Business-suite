from django.urls import path

from modules.leave import views

app_name = "leave"

urlpatterns = [
    path("", views.my_leave, name="index"),
    path("new/", views.request_create, name="create"),
    path("team/", views.team, name="team"),
    path("approvals/", views.approvals, name="approvals"),
    path("balances/", views.balances, name="balances"),
    path("adjust/", views.adjust, name="adjust"),
    path("settings/", views.leave_settings, name="settings"),
    path("types/new/", views.type_edit, name="type_create"),
    path("types/<uuid:pk>/", views.type_edit, name="type_edit"),
    path("holidays/<uuid:pk>/delete/", views.holiday_delete, name="holiday_delete"),
    path("<uuid:pk>/", views.request_detail, name="request"),
    path("<uuid:pk>/decide/", views.request_decide, name="decide"),
    path("<uuid:pk>/cancel/", views.request_cancel, name="cancel"),
]
