from core.modules import MenuItem, ModuleManifest, ModulePermission
from core.roles import Role

manifest = ModuleManifest(
    key="orders",
    name="Orders",
    version="0.1.0",
    description="Quotes, orders, invoices and payments.",
    depends_on=("contacts",),
    menus=(MenuItem("Orders", "orders:index", "view_orders"),),
    permissions=(
        ModulePermission("view_orders", "Can view orders", Role.STAFF),
        ModulePermission("manage_orders", "Can create and change orders", Role.MANAGER),
    ),
)
