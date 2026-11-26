from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import permission_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from core.exports import csv_response
from core.imports import import_page
from modules.inventory import imports, services
from modules.inventory.forms import LocationForm, ProductForm, StockChangeForm, TransferForm
from modules.inventory.models import Product, StockLocation, StockMovement

VIEW = "inventory.view_inventory"
MANAGE = "inventory.manage_inventory"
PAGE_SIZE = 50


@permission_required(VIEW, raise_exception=True)
@require_safe
def index(request):
    """Products with search, category and low-stock filters. HTMX gets the table only."""
    q = request.GET.get("q", "")
    category = request.GET.get("category", "")
    low = request.GET.get("low") == "1"
    show = request.GET.get("show", "active")
    active = {"active": True, "inactive": False}.get(show)
    products = services.search_products(q, category=category, active=active, low=low)
    page = Paginator(products, PAGE_SIZE).get_page(request.GET.get("page"))
    query = request.GET.copy()
    query.pop("page", None)
    context = {
        "page": page,
        "q": q,
        "category": category,
        "low": low,
        "show": show,
        "categories": services.categories(),
        "query": query.urlencode(),
    }
    template = (
        "inventory/_products.html" if request.headers.get("HX-Request") else "inventory/index.html"
    )
    return render(request, template, context)


@permission_required(VIEW, raise_exception=True)
@require_safe
def product(request, pk):
    item = services.get_product(pk)
    if item is None:
        raise Http404
    levels = item.levels.select_related("location").exclude(quantity=0)
    return render(
        request,
        "inventory/product.html",
        {
            "product": item,
            "levels": levels,
            "movements": services.movements(product=item)[:25],
            "has_history": services.product_has_history(item),
        },
    )


@permission_required(MANAGE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def product_create(request):
    form = ProductForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        item = form.save()
        messages.success(request, f"Added {item}.")
        return redirect(item)
    return _product_form(request, form, None)


@permission_required(MANAGE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def product_edit(request, pk):
    item = get_object_or_404(Product, pk=pk)
    form = ProductForm(request.POST or None, request.FILES or None, instance=item)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, f"Saved {item}.")
        return redirect(item)
    return _product_form(request, form, item)


def _product_form(request, form, item):
    return render(
        request,
        "inventory/product_form.html",
        {"form": form, "product": item, "categories": services.categories()},
    )


@permission_required(MANAGE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def product_delete(request, pk):
    item = get_object_or_404(Product, pk=pk)
    has_history = services.product_has_history(item)
    if request.method == "POST":
        try:
            services.delete_product(item)
        except services.StockError as error:
            messages.error(request, str(error))
            return redirect(item)
        messages.success(request, f"Deleted {item.sku}.")
        return redirect("inventory:index")
    return render(
        request, "inventory/product_delete.html", {"product": item, "has_history": has_history}
    )


@permission_required(MANAGE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def stock_change(request, pk):
    item = get_object_or_404(Product, pk=pk)
    form = StockChangeForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            if data["action"] == form.ADD:
                services.receive(
                    item,
                    data["quantity"],
                    location=data["location"],
                    note=data["note"],
                    kind=StockMovement.Kind.ADJUSTMENT,
                )
            elif data["action"] == form.REMOVE:
                services.issue(
                    item,
                    data["quantity"],
                    location=data["location"],
                    note=data["note"],
                    kind=StockMovement.Kind.ADJUSTMENT,
                )
            else:
                services.set_count(item, data["location"], data["quantity"], note=data["note"])
        except services.StockError as error:
            form.add_error(None, str(error))
        else:
            messages.success(request, f"Stock of {item.sku} updated.")
            return redirect(item)
    return render(request, "inventory/stock_change.html", {"form": form, "product": item})


@permission_required(MANAGE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def stock_transfer(request, pk):
    item = get_object_or_404(Product, pk=pk)
    form = TransferForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            services.transfer(
                item,
                data["from_location"],
                data["to_location"],
                data["quantity"],
                note=data["note"],
            )
        except services.StockError as error:
            form.add_error(None, str(error))
        else:
            messages.success(request, f"Moved {item.sku}.")
            return redirect(item)
    return render(request, "inventory/stock_transfer.html", {"form": form, "product": item})


@permission_required(VIEW, raise_exception=True)
@require_safe
def movement_list(request):
    location = None
    if request.GET.get("location"):
        location = StockLocation.objects.filter(pk=request.GET["location"]).first()
    kind = request.GET.get("kind", "")
    found = services.movements(location=location, kind=kind)
    q = request.GET.get("q", "").strip()
    if q:
        found = found.filter(Q(product__sku__icontains=q) | Q(reference__icontains=q))
    page = Paginator(found, PAGE_SIZE).get_page(request.GET.get("page"))
    query = request.GET.copy()
    query.pop("page", None)
    return render(
        request,
        "inventory/movements.html",
        {
            "page": page,
            "locations": StockLocation.objects.all(),
            "kinds": StockMovement.Kind.choices,
            "location": location,
            "kind": kind,
            "q": q,
            "query": query.urlencode(),
        },
    )


@permission_required(VIEW, raise_exception=True)
@require_safe
def location_list(request):
    services.default_location()
    return render(request, "inventory/locations.html", {"locations": StockLocation.objects.all()})


@permission_required(MANAGE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def location_edit(request, pk=None):
    location = get_object_or_404(StockLocation, pk=pk) if pk else None
    form = LocationForm(request.POST or None, instance=location)
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        messages.success(request, f"Saved {saved}.")
        return redirect("inventory:locations")
    return render(request, "inventory/location_form.html", {"form": form, "location": location})


@permission_required(MANAGE, raise_exception=True)
@require_POST
def location_make_default(request, pk):
    location = get_object_or_404(StockLocation, pk=pk)
    services.set_default_location(location)
    messages.success(request, f"{location} is now the default location.")
    return redirect("inventory:locations")


@permission_required(MANAGE, raise_exception=True)
@require_POST
def location_delete(request, pk):
    location = get_object_or_404(StockLocation, pk=pk)
    if location.is_default:
        messages.error(request, "Make another location the default first.")
    elif services.location_in_use(location):
        messages.error(request, f"{location} has stock history. Mark it inactive instead.")
    else:
        location.levels.all().delete()
        location.delete()
        messages.success(request, f"Deleted {location}.")
    return redirect("inventory:locations")


@permission_required(VIEW, raise_exception=True)
@require_safe
def export_products(request):
    """All products with the stock on hand, as CSV."""
    columns = [
        "sku",
        "name",
        "alt_code",
        "category",
        "unit",
        "sale_price",
        "cost_price",
        "track_stock",
        "reorder_level",
        "min_order_qty",
        "is_active",
        "on_hand",
    ]
    products = services.search_products(active=None).order_by("sku")
    rows = (
        [getattr(item, name) for name in columns[:-1]]
        + [Decimal(item.on_hand).quantize(Decimal("0.001"))]
        for item in products
    )
    return csv_response(f"products-{timezone.localdate().isoformat()}.csv", columns, rows)


@permission_required(MANAGE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def import_products(request):
    return import_page(
        request,
        title="Import products",
        intro="Add new products and update existing ones (matched by SKU). Empty cells keep "
        "what's already there.",
        columns=imports.PRODUCT_COLUMNS,
        save_row=imports.save_product,
        what="inventory.product",
        back_url=reverse("inventory:index"),
    )


@permission_required(MANAGE, raise_exception=True)
@require_http_methods(["GET", "POST"])
def import_stock(request):
    return import_page(
        request,
        title="Import stock counts",
        intro="Set how much of each product is at a location: opening stock, or a full count. "
        "Each change is recorded in the stock history.",
        columns=imports.STOCK_COLUMNS,
        save_row=imports.save_stock,
        what="inventory.stocklevel",
        back_url=reverse("inventory:index"),
    )
