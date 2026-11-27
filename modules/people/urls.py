from django.urls import path

from modules.people import views

app_name = "people"

urlpatterns = [
    path("", views.directory, name="index"),
    path("me/", views.me, name="me"),
    path("new/", views.employee_edit, name="create"),
    path("export/", views.export, name="export"),
    path("departments/", views.departments, name="departments"),
    path("departments/<uuid:pk>/delete/", views.department_delete, name="department_delete"),
    path("<uuid:pk>/", views.employee_detail, name="employee"),
    path("<uuid:pk>/edit/", views.employee_edit, name="edit"),
    path("<uuid:pk>/delete/", views.employee_delete, name="delete"),
    path("<uuid:pk>/documents/new/", views.document_add, name="document_add"),
    path("documents/<uuid:pk>/", views.document_file, name="document"),
    path("documents/<uuid:pk>/delete/", views.document_delete, name="document_delete"),
]
