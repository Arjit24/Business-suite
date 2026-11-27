from django.urls import path

from modules.expenses import views

app_name = "expenses"

urlpatterns = [
    path("", views.expense_list, name="index"),
    path("new/", views.expense_edit, name="create"),
    path("export/", views.export, name="export"),
    path("to-invoice/", views.to_invoice, name="to_invoice"),
    path("categories/", views.category_list, name="categories"),
    path("categories/new/", views.category_edit, name="category_create"),
    path("categories/<uuid:pk>/", views.category_edit, name="category_edit"),
    path("<uuid:pk>/", views.expense_detail, name="expense"),
    path("<uuid:pk>/edit/", views.expense_edit, name="edit"),
    path("<uuid:pk>/delete/", views.expense_delete, name="delete"),
    path("<uuid:pk>/receipt/", views.receipt, name="receipt"),
]
