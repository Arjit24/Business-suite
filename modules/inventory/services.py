"""The way other modules work with products and stock. Don't import the models elsewhere.

Products are passed around by id; `product_info()` gives a plain snapshot
(SKU, name, unit, prices) that a document can keep. Every stock change is a
`StockMovement` plus an update to the matching `StockLevel`, inside one
transaction, with the level row locked so two sales can't both take the
last item.
"""

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import DecimalField, F, OuterRef, Q, QuerySet, Subquery, Sum, Value
from django.db.models.functions import Coalesce

from modules.inventory.models import ZERO, Product, StockLevel, StockLocation, StockMovement

Kind = StockMovement.Kind
DEFAULT_LOCATION_NAME = "Main"


class StockError(ValueError):
    """A stock change can't be made; the message says why."""


class InsufficientStock(StockError):
    def __init__(self, shortages):
        self.shortages = shortages  # [(product, wanted, available), …]
        listed = "; ".join(
            f"{p.sku} (needs {_fmt(wanted)}, {_fmt(available)} available)"
            for p, wanted, available in shortages
        )
        super().__init__(f"Not enough stock: {listed}.")


@dataclass(frozen=True)
class ProductInfo:
    id: object
    sku: str
    name: str
    unit: str
    sale_price: Decimal
    cost_price: Decimal
    track_stock: bool
    is_active: bool


def _fmt(quantity: Decimal) -> str:
    return f"{quantity.normalize():f}"


def _quantity(value) -> Decimal:
    quantity = Decimal(str(value))
    if not quantity.is_finite() or quantity <= 0:
        raise StockError("The quantity must be more than zero.")
    return quantity.quantize(Decimal("0.001"))


# --- locations --------------------------------------------------------------


def default_location() -> StockLocation:
    """The default location, created (as "Main") the first time it's needed."""
    location = StockLocation.objects.filter(is_default=True).first()
    if location:
        return location
    with transaction.atomic():
        location = StockLocation.objects.filter(name__iexact=DEFAULT_LOCATION_NAME).first()
        if location is None:
            location = StockLocation(name=DEFAULT_LOCATION_NAME)
        location.is_default = True
        location.is_active = True
        location.save()
    return location


def active_locations() -> QuerySet:
    default_location()
    return StockLocation.objects.filter(is_active=True)


@transaction.atomic
def set_default_location(location: StockLocation) -> None:
    for other in StockLocation.objects.filter(is_default=True).exclude(pk=location.pk):
        other.is_default = False
        other.save()
    location.is_default = True
    location.is_active = True
    location.save()


def location_in_use(location: StockLocation) -> bool:
    return location.movements.exists()


# --- products ---------------------------------------------------------------


def _on_hand_subquery():
    total = (
        StockLevel.objects.filter(product=OuterRef("pk"))
        .values("product")
        .annotate(total=Sum("quantity"))
        .values("total")
    )
    return Coalesce(
        Subquery(total, output_field=DecimalField(max_digits=14, decimal_places=3)),
        Value(ZERO),
        output_field=DecimalField(max_digits=14, decimal_places=3),
    )


def with_on_hand(products: QuerySet) -> QuerySet:
    return products.annotate(on_hand=_on_hand_subquery())


def get_product(product_id) -> Product | None:
    try:
        return with_on_hand(Product.objects.all()).filter(pk=product_id).first()
    except (ValidationError, ValueError, TypeError):  # not a valid id
        return None


def get_product_by_sku(sku: str) -> Product | None:
    return with_on_hand(Product.objects.all()).filter(sku__iexact=sku.strip()).first()


def product_info(product_id) -> ProductInfo | None:
    product = get_product(product_id)
    if product is None:
        return None
    return ProductInfo(
        id=product.pk,
        sku=product.sku,
        name=product.name,
        unit=product.unit,
        sale_price=product.sale_price,
        cost_price=product.cost_price,
        track_stock=product.track_stock,
        is_active=product.is_active,
    )


def search_products(
    query: str = "", *, category: str = "", active: bool | None = True, low: bool = False
) -> QuerySet:
    """Products matching `query` in SKU, other code or name, with `on_hand`."""
    products = with_on_hand(Product.objects.all())
    query = query.strip()
    if query:
        products = products.filter(
            Q(sku__icontains=query) | Q(alt_code__icontains=query) | Q(name__icontains=query)
        )
    if category:
        products = products.filter(category__iexact=category)
    if active is not None:
        products = products.filter(is_active=active)
    if low:
        products = products.filter(
            track_stock=True, reorder_level__gt=0, on_hand__lte=F("reorder_level")
        )
    return products


def low_stock() -> QuerySet:
    return search_products(low=True)


def categories() -> list[str]:
    names = Product.objects.exclude(category="").values_list("category", flat=True)
    return sorted({name.strip() for name in names}, key=str.lower)


def has_products() -> bool:
    return Product.objects.filter(is_active=True).exists()


def find_product(text: str) -> Product | None:
    """The product someone typed: its SKU, other code, name or "SKU · name"."""
    text = " ".join(text.split())
    if not text:
        return None
    products = Product.objects.filter(is_active=True)
    exact = products.filter(Q(sku__iexact=text) | Q(alt_code__iexact=text)).first()
    if exact is None:
        named = list(products.filter(name__iexact=text)[:2])
        exact = named[0] if len(named) == 1 else None
    if exact is None and " · " in text:
        exact = products.filter(sku__iexact=text.split(" · ")[0]).first()
    return exact


def product_labels(product_ids) -> dict[str, str]:
    """{id: "SKU · name"} for the products that still exist."""
    found = Product.objects.filter(pk__in=[pk for pk in product_ids if pk])
    return {str(p.pk): str(p) for p in found.only("pk", "sku", "name")}


def unit_costs(product_ids) -> dict:
    """{id: cost price} for the products kept in stock; others are left out."""
    found = Product.objects.filter(pk__in=list(product_ids), track_stock=True)
    return dict(found.values_list("pk", "cost_price"))


def product_has_history(product: Product) -> bool:
    return product.movements.exists()


def delete_product(product: Product) -> None:
    """Delete a product with no stock history. Otherwise mark it inactive instead."""
    if product_has_history(product):
        raise StockError(
            f"{product.sku} has stock history, so it can't be deleted. Mark it inactive instead."
        )
    product.delete()


# --- stock ------------------------------------------------------------------


def on_hand(product: Product, location: StockLocation | None = None) -> Decimal:
    levels = StockLevel.objects.filter(product=product)
    if location is not None:
        levels = levels.filter(location=location)
    return levels.aggregate(total=Sum("quantity"))["total"] or ZERO


def _locked_level(product: Product, location: StockLocation) -> StockLevel:
    StockLevel.objects.get_or_create(product=product, location=location)
    return StockLevel.objects.select_for_update().get(product=product, location=location)


def _move(level, change, kind, *, reference="", note="", source=None) -> StockMovement:
    level.quantity += change
    level.save()
    source_type, source_id = source or ("", "")
    return StockMovement.objects.create(
        product=level.product,
        location=level.location,
        kind=kind,
        quantity=change,
        balance_after=level.quantity,
        reference=reference,
        note=note,
        source_type=source_type,
        source_id=str(source_id),
    )


@transaction.atomic
def receive(
    product, quantity, *, location=None, reference="", note="", source=None, kind=Kind.RECEIPT
) -> StockMovement:
    """Add stock (bought, returned, found)."""
    level = _locked_level(product, location or default_location())
    return _move(level, _quantity(quantity), kind, reference=reference, note=note, source=source)


@transaction.atomic
def issue(
    product,
    quantity,
    *,
    location=None,
    reference="",
    note="",
    source=None,
    kind=Kind.ISSUE,
    allow_negative=False,
) -> StockMovement:
    """Take stock out (sold, used, damaged). Refuses to go below zero by default."""
    quantity = _quantity(quantity)
    level = _locked_level(product, location or default_location())
    if not allow_negative and level.quantity < quantity:
        raise InsufficientStock([(product, quantity, level.quantity)])
    return _move(level, -quantity, kind, reference=reference, note=note, source=source)


@transaction.atomic
def set_count(product, location, counted, *, note="") -> StockMovement | None:
    """A stock count: set the quantity at a location to what was counted."""
    counted = Decimal(str(counted))
    if not counted.is_finite() or counted < 0:
        raise StockError("The count can't be negative.")
    level = _locked_level(product, location)
    change = counted.quantize(Decimal("0.001")) - level.quantity
    if change == 0:
        return None
    return _move(level, change, Kind.ADJUSTMENT, note=note or "Stock count")


@transaction.atomic
def transfer(product, from_location, to_location, quantity, *, note="") -> None:
    """Move stock between locations."""
    if from_location == to_location:
        raise StockError("Choose two different locations.")
    quantity = _quantity(quantity)
    # Lock in a fixed order so two opposite transfers can't deadlock.
    first, second = sorted([from_location, to_location], key=lambda loc: str(loc.pk))
    levels = {loc.pk: _locked_level(product, loc) for loc in (first, second)}
    source = levels[from_location.pk]
    if source.quantity < quantity:
        raise InsufficientStock([(product, quantity, source.quantity)])
    note = note or f"{from_location} → {to_location}"
    _move(source, -quantity, Kind.TRANSFER, note=note)
    _move(levels[to_location.pk], quantity, Kind.TRANSFER, note=note)


def _grouped(lines):
    """[{"product_id", "quantity"}, …] → {product: total} for stock-tracked products."""
    wanted = defaultdict(lambda: ZERO)
    for line in lines:
        if not line.get("product_id"):
            continue
        quantity = Decimal(str(line["quantity"]))
        if quantity <= 0:
            continue
        wanted[str(line["product_id"])] += quantity
    products = Product.objects.filter(pk__in=list(wanted), track_stock=True)
    return {product: wanted[str(product.pk)] for product in products.order_by("pk")}


@transaction.atomic
def issue_lines(lines, *, reference="", source=None, location=None, kind=Kind.ISSUE) -> list:
    """Take out stock for document lines, all or nothing.

    Lines without a product, or for products that don't track stock, are
    skipped. Raises InsufficientStock listing every short product.
    """
    location = location or default_location()
    wanted = _grouped(lines)
    levels = {product: _locked_level(product, location) for product in wanted}
    shortages = [
        (product, quantity, levels[product].quantity)
        for product, quantity in wanted.items()
        if levels[product].quantity < quantity
    ]
    if shortages:
        raise InsufficientStock(shortages)
    return [
        _move(levels[product], -quantity, kind, reference=reference, source=source)
        for product, quantity in wanted.items()
    ]


@transaction.atomic
def receive_lines(lines, *, reference="", source=None, location=None, kind=Kind.RECEIPT) -> list:
    """Add stock for document lines (purchase receipts, returns)."""
    location = location or default_location()
    wanted = _grouped(lines)
    return [
        _move(_locked_level(product, location), quantity, kind, reference=reference, source=source)
        for product, quantity in wanted.items()
    ]


def movements(*, product=None, location=None, kind="", source_id="") -> QuerySet:
    found = StockMovement.objects.select_related("product", "location")
    if product is not None:
        found = found.filter(product=product)
    if location is not None:
        found = found.filter(location=location)
    if kind in Kind.values:
        found = found.filter(kind=kind)
    if source_id:
        found = found.filter(source_id=str(source_id))
    return found


def moved(source_type, source_ids) -> dict:
    """{product id: quantity} these documents moved in all: more than zero came
    in, less than zero went out."""
    found = StockMovement.objects.filter(
        source_type=source_type, source_id__in=[str(pk) for pk in source_ids]
    )
    return dict(found.values_list("product_id").annotate(net=Sum("quantity")).order_by())


def stock_summary() -> dict:
    """Numbers for the dashboard: products, units on hand, stock value at cost,
    and how many products are low. One query."""
    fields = ("pk", "cost_price", "track_stock", "reorder_level")
    units, value, count, low = ZERO, ZERO, 0, 0
    for product in search_products().only(*fields):
        count += 1
        if not product.track_stock:
            continue
        on_hand = product.on_hand or ZERO
        units += on_hand
        value += on_hand * (product.cost_price or ZERO)
        if product.reorder_level and product.reorder_level > 0 and on_hand <= product.reorder_level:
            low += 1
    return {
        "products": count,
        "units": units,
        "value": value.quantize(Decimal("0.01")),
        "low": low,
    }


def stock_value_by_category() -> list[dict]:
    """Stock on hand at cost, per product category, biggest first."""
    totals = defaultdict(lambda: {"units": ZERO, "value": ZERO})
    for product in search_products().filter(track_stock=True).only("category", "cost_price"):
        on_hand = product.on_hand or ZERO
        row = totals[product.category.strip() or "No category"]
        row["units"] += on_hand
        row["value"] += on_hand * (product.cost_price or ZERO)
    rows = [{"category": name, **values} for name, values in totals.items()]
    for row in rows:
        row["value"] = row["value"].quantize(Decimal("0.01"))
    return sorted(rows, key=lambda r: r["value"], reverse=True)
