from django.urls import path

from modules.inventory import views

app_name = "inventory"

urlpatterns = [
    path("", views.index, name="index"),
    path("products/new/", views.product_create, name="product_create"),
    path("products/export/", views.export_products, name="export"),
    path("products/import/", views.import_products, name="import_products"),
    path("stock/import/", views.import_stock, name="import_stock"),
    path("products/<uuid:pk>/", views.product, name="product"),
    path("products/<uuid:pk>/edit/", views.product_edit, name="product_edit"),
    path("products/<uuid:pk>/delete/", views.product_delete, name="product_delete"),
    path("products/<uuid:pk>/stock/", views.stock_change, name="stock_change"),
    path("products/<uuid:pk>/move/", views.stock_transfer, name="stock_transfer"),
    path("movements/", views.movement_list, name="movements"),
    path("locations/", views.location_list, name="locations"),
    path("locations/new/", views.location_edit, name="location_create"),
    path("locations/<uuid:pk>/", views.location_edit, name="location_edit"),
    path("locations/<uuid:pk>/default/", views.location_make_default, name="location_default"),
    path("locations/<uuid:pk>/delete/", views.location_delete, name="location_delete"),
]
