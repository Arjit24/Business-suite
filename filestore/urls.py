from django.urls import path

from filestore import views

urlpatterns = [
    path("settings/files/", views.files_page, name="files"),
    path("media/<path:path>", views.media, name="media"),
]
