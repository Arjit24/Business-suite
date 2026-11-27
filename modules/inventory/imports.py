"""Import products and opening stock from CSV or Excel (see core.imports)."""

from core.imports import Column, RowError, boolean, decimal
from modules.inventory import services
from modules.inventory.models import Product, StockLocation

PRODUCT_COLUMNS = [
    Column(
        "sku",
        required=True,
        aliases=("code", "item code", "edp"),
        example="TEA-250",
        help="Your code. A product with the same SKU is updated.",
    ),
    Column(
        "name",
        aliases=("product", "item"),
        example="Assam tea 250 g",
        help="Required for new products.",
    ),
    Column("alt_code", aliases=("other code", "barcode"), example="8901234567890"),
    Column("category", example="Tea"),
    Column("description", aliases=("short description",)),
    Column("unit", example="box", help="each, kg, box… (default: each)"),
    Column("sale_price", decimal, aliases=("price", "list price"), example="4.50"),
    Column("cost_price", decimal, aliases=("cost",), example="2.75"),
    Column("track_stock", boolean, example="yes", help="yes or no (default: yes)"),
    Column("reorder_level", decimal, example="10"),
    Column("min_order_qty", decimal, aliases=("minimum order quantity", "moq"), example="0"),
    Column("is_active", boolean, aliases=("active",), example="yes"),
]
FIELDS = [c.name for c in PRODUCT_COLUMNS if c.name != "sku"]


def save_product(values) -> str:
    product = services.get_product_by_sku(values["sku"])
    created = product is None
    if created:
        if not values.get("name"):
            raise RowError("name is required for a new product.")
        product = Product(sku=values["sku"])
    changed = False
    for name in FIELDS:
        value = values.get(name)
        if value in (None, ""):
            continue  # empty cell: keep what's there (or the default)
        if getattr(product, name) != value:
            setattr(product, name, value)
            changed = True
    if not created and not changed:
        return "skipped"
    product.full_clean()
    product.save()
    return "created" if created else "updated"


STOCK_COLUMNS = [
    Column("sku", required=True, aliases=("code", "item code", "edp"), example="TEA-250"),
    Column(
        "quantity",
        decimal,
        required=True,
        aliases=("qty", "count", "on hand"),
        example="24",
        help="What's there now. Replaces the current quantity at that location.",
    ),
    Column("location", example="Main", help="A location name. Empty: the default location."),
]


def save_stock(values) -> str:
    product = services.get_product_by_sku(values["sku"])
    if product is None:
        raise RowError(f"No product with SKU {values['sku']}. Import the products first.")
    if not product.track_stock:
        raise RowError(f"{product.sku} doesn't track stock.")
    if values.get("location"):
        location = StockLocation.objects.filter(name__iexact=values["location"]).first()
        if location is None:
            raise RowError(f"No location called {values['location']}. Add it in Locations first.")
    else:
        location = services.default_location()
    if values["quantity"] < 0:
        raise RowError("The quantity can't be negative.")
    movement = services.set_count(product, location, values["quantity"], note="Imported")
    return "updated" if movement else "skipped"
