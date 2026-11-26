from core.modules import MenuItem, ModuleManifest, ModulePermission
from core.roles import Role

manifest = ModuleManifest(
    key="inventory",
    name="Inventory",
    version="0.1.0",
    description="Products, stock levels and locations.",
    menus=(MenuItem("Inventory", "inventory:index", "view_inventory"),),
    permissions=(
        ModulePermission("view_inventory", "Can view inventory", Role.STAFF),
        ModulePermission("manage_inventory", "Can change stock and products", Role.MANAGER),
    ),
)
