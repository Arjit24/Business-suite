from django.urls import path

from . import views

urlpatterns = [
    path("businesses", views.businesses, name="businesses"),
    path("business/close", views.close, name="close"),
    path("business/website", views.website, name="website"),
    path("devices", views.devices, name="devices"),
    path("devices/<uuid:device_id>", views.device, name="device"),
    path("challenge", views.challenge, name="challenge"),
    path("tokens", views.tokens, name="tokens"),
    path("members", views.members, name="members"),
    path("members/<uuid:member_id>", views.member, name="member"),
    path("members/<uuid:member_id>/reissue", views.reissue, name="reissue"),
    path("keys", views.keys, name="keys"),
]
