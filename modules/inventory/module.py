from core.modules import MenuItem, ModuleManifest, ModulePermission
from core.roles import Role

manifest = ModuleManifest(
    key="inventory",
    name="Inventory",
    version="0.2.0",
    description="Products, stock levels, locations and stock history, with low-stock alerts.",
    menus=(
        MenuItem(
            "Inventory",
            "inventory:index",
            "view_inventory",
            icon="package",
            children=(
                MenuItem("Products and stock", "inventory:index"),
                MenuItem("Stock history", "inventory:movements"),
                MenuItem("Locations", "inventory:locations"),
                MenuItem("Import", "inventory:import_products", "manage_inventory"),
            ),
        ),
    ),
    permissions=(
        ModulePermission("view_inventory", "Can view inventory", Role.STAFF),
        ModulePermission("manage_inventory", "Can change stock and products", Role.MANAGER),
    ),
    dashboard_widget="inventory/_widget.html",
    dashboard_section="operations",
    dashboard_stats="inventory/_stats.html",
    quick_actions=(
        MenuItem("Add product", "inventory:product_create", "manage_inventory", "package-plus"),
    ),
    hooks={"guide.steps": "modules.inventory.guide.steps"},
)
