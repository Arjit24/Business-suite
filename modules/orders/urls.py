from django.urls import path

from modules.orders import views

app_name = "orders"

urlpatterns = [
    path("", views.index, name="index"),
    path("settings/taxes/", views.tax_rates, name="tax_rates"),
    path("settings/taxes/new/", views.tax_rate_edit, name="tax_rate_create"),
    path("settings/taxes/<uuid:pk>/", views.tax_rate_edit, name="tax_rate_edit"),
    path("settings/numbering/", views.numbering, name="numbering"),
    path("payments/<uuid:pk>/delete/", views.payment_delete, name="payment_delete"),
    path("<uuid:pk>/", views.detail, name="detail"),
    path("<uuid:pk>/edit/", views.edit, name="edit"),
    path("<uuid:pk>/pdf/", views.document_pdf, name="pdf"),
    path("<uuid:pk>/email/", views.email_document, name="email"),
    path("<uuid:pk>/delete/", views.delete, name="delete"),
    path("<uuid:pk>/do/<str:name>/", views.action, name="action"),
    path("<uuid:pk>/make/<str:kind>/", views.convert, name="convert"),
    path("<uuid:pk>/receive/", views.receive, name="receive"),
    path("<uuid:pk>/payments/new/", views.payment_create, name="payment_create"),
    path("<str:kind>/", views.document_list, name="list"),
    path("<str:kind>/new/", views.create, name="create"),
    path("<str:kind>/export/", views.export, name="export"),
]
