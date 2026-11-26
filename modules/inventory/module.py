from core.modules import MenuItem, ModuleManifest

manifest = ModuleManifest(
    key="inventory",
    name="Inventory",
    version="0.1.0",
    description="Products, stock levels and locations.",
    menus=(MenuItem("Inventory", "inventory:index", "view_inventory"),),
    permissions=(
        ("view_inventory", "Can view inventory"),
        ("manage_inventory", "Can change stock and products"),
    ),
)
