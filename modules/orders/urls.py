from django.urls import path

from modules.orders import views

app_name = "orders"

urlpatterns = [
    path("", views.index, name="index"),
    path("settings/taxes/", views.tax_rates, name="tax_rates"),
    path("settings/taxes/new/", views.tax_rate_edit, name="tax_rate_create"),
    path("settings/taxes/<uuid:pk>/", views.tax_rate_edit, name="tax_rate_edit"),
    path("settings/numbering/", views.numbering, name="numbering"),
    path("products/", views.products, name="products"),
    path("payments/<uuid:pk>/delete/", views.payment_delete, name="payment_delete"),
    path("recurring/", views.recurring_list, name="recurring"),
    path("recurring/<uuid:pk>/", views.recurring_edit, name="recurring_edit"),
    path("recurring/<uuid:pk>/toggle/", views.recurring_toggle, name="recurring_toggle"),
    path("<uuid:invoice>/repeat/", views.recurring_edit, name="repeat"),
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
    path("<str:kind>/preview/", views.preview, name="preview"),
    path("<str:kind>/export/", views.export, name="export"),
]
