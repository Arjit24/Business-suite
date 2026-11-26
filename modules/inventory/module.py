from core.modules import MenuItem, ModuleManifest, ModulePermission
from core.roles import Role

manifest = ModuleManifest(
    key="inventory",
    name="Inventory",
    version="0.2.0",
    description="Products, stock levels, locations and stock history, with low-stock alerts.",
    menus=(MenuItem("Inventory", "inventory:index", "view_inventory"),),
    permissions=(
        ModulePermission("view_inventory", "Can view inventory", Role.STAFF),
        ModulePermission("manage_inventory", "Can change stock and products", Role.MANAGER),
    ),
    dashboard_widget="inventory/_widget.html",
)
