import io
from decimal import Decimal

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, connection, transaction
from PIL import Image

from core.models import AppendOnlyError, AuditEntry, User
from core.modules import enable
from core.roles import Role, assign_role
from modules.inventory import services
from modules.inventory.models import Product, StockLocation, StockMovement

pytestmark = pytest.mark.django_db
D = Decimal


@pytest.fixture(autouse=True)
def inventory_on():
    enable("inventory")


@pytest.fixture
def tea():
    return Product.objects.create(sku="TEA-01", name="Assam tea 250 g", sale_price=D("4.50"))


@pytest.fixture
def store():
    return StockLocation.objects.create(name="Store room")


def signed_in(client, role):
    user = User.objects.create_user(f"user-{role.name.lower()}")
    assign_role(user, role)
    client.force_login(user)
    return user


# --- services ---------------------------------------------------------------


def test_default_location_is_created_once():
    first = services.default_location()
    assert first.name == "Main" and first.is_default
    assert services.default_location() == first
    assert StockLocation.objects.count() == 1


def test_only_one_default_location(store):
    services.default_location()
    with pytest.raises(IntegrityError), transaction.atomic():
        StockLocation.objects.create(name="Other", is_default=True)
    services.set_default_location(store)
    assert list(StockLocation.objects.filter(is_default=True)) == [store]


def test_receive_and_issue_keep_a_balance(tea):
    services.receive(tea, 10, reference="PO-0001")
    services.issue(tea, D("2.5"), reference="INV-0001")
    assert services.on_hand(tea) == D("7.5")
    latest = services.movements(product=tea).first()
    assert (latest.kind, latest.quantity, latest.balance_after) == ("issue", D("-2.5"), D("7.5"))


def test_issue_refuses_to_go_below_zero(tea):
    services.receive(tea, 1)
    with pytest.raises(services.InsufficientStock, match="TEA-01 \\(needs 2, 1 available\\)"):
        services.issue(tea, 2)
    assert services.on_hand(tea) == 1
    if connection.vendor == "postgresql":
        # The database refuses negative stock too (migration 0002_db_rules).
        with pytest.raises(IntegrityError), transaction.atomic():
            services.issue(tea, 2, allow_negative=True)
        assert services.on_hand(tea) == 1
    else:
        services.issue(tea, 2, allow_negative=True)
        assert services.on_hand(tea) == -1


@pytest.mark.parametrize("bad", [0, -1, "NaN"])
def test_quantities_must_be_positive(tea, bad):
    with pytest.raises(services.StockError):
        services.receive(tea, bad)


def test_count_sets_quantity_at_location(tea, store):
    services.receive(tea, 5, location=store)
    movement = services.set_count(tea, store, 3, note="Monthly count")
    assert movement.quantity == -2 and movement.kind == "adjustment"
    assert services.set_count(tea, store, 3) is None  # nothing to change
    assert services.on_hand(tea, store) == 3


def test_transfer_moves_between_locations(tea, store):
    main = services.default_location()
    services.receive(tea, 5)
    services.transfer(tea, main, store, 2)
    assert (services.on_hand(tea, main), services.on_hand(tea, store)) == (3, 2)
    with pytest.raises(services.InsufficientStock):
        services.transfer(tea, store, main, 3)
    with pytest.raises(services.StockError, match="two different"):
        services.transfer(tea, store, store, 1)


def test_issue_lines_is_all_or_nothing(tea):
    milk = Product.objects.create(sku="MILK", name="Milk")
    service = Product.objects.create(sku="DELIVERY", name="Delivery", track_stock=False)
    services.receive(tea, 5)
    lines = [
        {"product_id": tea.pk, "quantity": 3},
        {"product_id": tea.pk, "quantity": 1},  # same product twice: 4 in total
        {"product_id": milk.pk, "quantity": 1},  # none in stock
        {"product_id": service.pk, "quantity": 1},  # not tracked: skipped
        {"product_id": None, "quantity": 1},  # free-text line
    ]
    with pytest.raises(services.InsufficientStock) as info:
        services.issue_lines(lines, reference="INV-0002")
    assert [p.sku for p, _, _ in info.value.shortages] == ["MILK"]
    assert services.on_hand(tea) == 5  # nothing taken

    moved = services.issue_lines(lines[:2] + lines[3:], reference="INV-0002", source=("x", "1"))
    assert [(m.product.sku, m.quantity) for m in moved] == [("TEA-01", -4)]
    assert services.movements(source_id="1").count() == 1


def test_receive_lines(tea):
    services.receive_lines([{"product_id": str(tea.pk), "quantity": "2.5"}], reference="PO-1")
    assert services.on_hand(tea) == D("2.5")


def test_movements_are_append_only(tea):
    movement = services.receive(tea, 1)
    movement.note = "changed"
    with pytest.raises(AppendOnlyError):
        movement.save()
    with pytest.raises(AppendOnlyError):
        movement.delete()
    with pytest.raises(AppendOnlyError):
        StockMovement.objects.all().delete()
    with pytest.raises(AppendOnlyError):
        StockMovement.objects.update(note="x")


def test_low_stock(tea):
    Product.objects.create(sku="SUGAR", name="Sugar", reorder_level=5)  # 0 on hand → low
    tea.reorder_level = 2
    tea.save()
    services.receive(tea, 3)
    assert [p.sku for p in services.low_stock()] == ["SUGAR"]
    services.issue(tea, 1)
    assert {p.sku for p in services.low_stock()} == {"SUGAR", "TEA-01"}


def test_sku_is_unique_ignoring_case(tea):
    with pytest.raises(IntegrityError), transaction.atomic():
        Product.objects.create(sku="tea-01", name="Copy")


def test_product_info_and_lookup(tea):
    info = services.product_info(tea.pk)
    assert (info.sku, info.sale_price, info.track_stock) == ("TEA-01", D("4.50"), True)
    assert services.product_info("not-a-uuid") is None
    assert services.get_product_by_sku(" tea-01 ") == tea


def test_delete_product_only_without_history(tea):
    services.receive(tea, 1)
    with pytest.raises(services.StockError, match="inactive"):
        services.delete_product(tea)
    fresh = Product.objects.create(sku="NEW", name="New")
    services.delete_product(fresh)
    assert not Product.objects.filter(sku="NEW").exists()


def test_stock_changes_are_audited(tea):
    services.receive(tea, 2)
    types = set(AuditEntry.objects.values_list("object_type", flat=True))
    assert {"inventory.product", "inventory.stocklevel", "inventory.stockmovement"} <= types


# --- pages ------------------------------------------------------------------


def test_staff_can_view_but_not_change(client, tea):
    signed_in(client, Role.STAFF)
    assert client.get("/inventory/").status_code == 200
    assert client.get(f"/inventory/products/{tea.pk}/").status_code == 200
    assert client.get("/inventory/products/new/").status_code == 403
    assert client.post(f"/inventory/products/{tea.pk}/stock/", {}).status_code == 403


def test_module_off_hides_pages(client):
    from core.modules import disable

    signed_in(client, Role.OWNER)
    disable("inventory")
    assert client.get("/inventory/").status_code == 404


def test_search_and_htmx_results(client, tea):
    Product.objects.create(sku="MUG", name="Mug")
    signed_in(client, Role.STAFF)
    response = client.get("/inventory/", {"q": "assam"}, HTTP_HX_REQUEST="true")
    assert [p.sku for p in response.context["page"]] == ["TEA-01"]
    assert b"<html" not in response.content


def test_add_product_rejects_duplicate_sku(client, tea):
    signed_in(client, Role.MANAGER)
    data = {
        "sku": "tea-01",
        "name": "Dup",
        "unit": "each",
        "sale_price": "1",
        "cost_price": "0",
        "reorder_level": "0",
        "min_order_qty": "0",
        "track_stock": "on",
        "is_active": "on",
    }
    response = client.post("/inventory/products/new/", data)
    assert b"already has this SKU" in response.content
    data["sku"] = "TEA-02"
    response = client.post("/inventory/products/new/", data)
    assert response.status_code == 302
    assert Product.objects.filter(sku="TEA-02").exists()


def test_change_stock_page(client, tea):
    signed_in(client, Role.MANAGER)
    url = f"/inventory/products/{tea.pk}/stock/"
    location = services.default_location().pk
    client.post(url, {"action": "add", "location": location, "quantity": "5", "note": "Delivery"})
    client.post(url, {"action": "remove", "location": location, "quantity": "1"})
    assert services.on_hand(tea) == 4
    response = client.post(url, {"action": "remove", "location": location, "quantity": "9"})
    assert b"Not enough stock" in response.content
    client.post(url, {"action": "count", "location": location, "quantity": "10"})
    assert services.on_hand(tea) == 10


def test_move_stock_page(client, tea, store):
    signed_in(client, Role.MANAGER)
    services.receive(tea, 3)
    main = services.default_location()
    client.post(
        f"/inventory/products/{tea.pk}/move/",
        {"from_location": main.pk, "to_location": store.pk, "quantity": "2"},
    )
    assert services.on_hand(tea, store) == 2


def test_delete_page_refuses_with_history(client, tea):
    signed_in(client, Role.MANAGER)
    services.receive(tea, 1)
    client.post(f"/inventory/products/{tea.pk}/delete/")
    assert Product.objects.filter(pk=tea.pk).exists()


def test_locations_pages(client, store):
    signed_in(client, Role.MANAGER)
    main = services.default_location()
    client.post(f"/inventory/locations/{store.pk}/default/")
    store.refresh_from_db()
    main.refresh_from_db()
    assert store.is_default and not main.is_default
    client.post(f"/inventory/locations/{store.pk}/delete/")  # the default: refused
    assert StockLocation.objects.filter(pk=store.pk).exists()
    client.post(f"/inventory/locations/{main.pk}/delete/")  # unused: deleted
    assert not StockLocation.objects.filter(pk=main.pk).exists()
    response = client.post("/inventory/locations/new/", {"name": "store ROOM", "sort_order": "0"})
    assert b"already has this name" in response.content


def test_export_csv_escapes_formulas(client, tea):
    Product.objects.create(sku="=CMD()", name="+evil", sale_price=D("-1") * 0)
    services.receive(tea, 2)
    signed_in(client, Role.STAFF)
    response = client.get("/inventory/products/export/")
    text = response.content.decode("utf-8-sig")
    assert response["Content-Type"].startswith("text/csv")
    assert "TEA-01,Assam tea 250 g" in text and ",2.000" in text
    assert "'=CMD(),'+evil" in text


def _png():
    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), "red").save(buffer, "PNG")
    return SimpleUploadedFile("tea.png", buffer.getvalue(), content_type="image/png")


def test_product_image_needs_sign_in(client, tea):
    signed_in(client, Role.MANAGER)
    data = {
        "sku": "TEA-01",
        "name": tea.name,
        "unit": "each",
        "sale_price": "4.50",
        "cost_price": "0",
        "reorder_level": "0",
        "min_order_qty": "0",
        "track_stock": "on",
        "is_active": "on",
        "image": _png(),
    }
    client.post(f"/inventory/products/{tea.pk}/edit/", data)
    tea.refresh_from_db()
    assert tea.image.name.startswith("products/")
    url = tea.image.url
    assert client.get(url).status_code == 200
    client.logout()
    assert client.get(url).status_code == 302  # to sign-in


def test_not_an_image_is_refused(client, tea):
    signed_in(client, Role.MANAGER)
    fake = SimpleUploadedFile("x.png", b"not an image", content_type="image/png")
    data = {
        "sku": "TEA-01",
        "name": "x",
        "unit": "each",
        "sale_price": "1",
        "cost_price": "0",
        "reorder_level": "0",
        "min_order_qty": "0",
        "image": fake,
    }
    response = client.post(f"/inventory/products/{tea.pk}/edit/", data)
    assert response.status_code == 200 and b"valid image" in response.content


def test_dashboard_widget_shows_low_stock(client):
    Product.objects.create(sku="SUGAR", name="Sugar", reorder_level=5)
    signed_in(client, Role.STAFF)
    content = client.get("/dashboard/panels/").content
    assert b'<span class="stat-value bad">1</span>' in content
    assert b"SUGAR \xc2\xb7 Sugar" in content


def test_stock_summary(tea):
    tea.cost_price = D("2.00")
    tea.reorder_level = 10
    tea.save()
    services.receive(tea, 4)
    Product.objects.create(sku="SVC", name="Tasting", track_stock=False)
    summary = services.stock_summary()
    assert summary["products"] == 2
    assert summary["units"] == D("4") and summary["value"] == D("8.00")
    assert summary["low"] == 1
