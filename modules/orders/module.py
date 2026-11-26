from core.modules import MenuItem, ModuleManifest

manifest = ModuleManifest(
    key="orders",
    name="Orders",
    version="0.1.0",
    description="Quotes, orders, invoices and payments.",
    depends_on=("contacts",),
    menus=(MenuItem("Orders", "orders:index", "view_orders"),),
    permissions=(
        ("view_orders", "Can view orders"),
        ("manage_orders", "Can create and change orders"),
    ),
)
