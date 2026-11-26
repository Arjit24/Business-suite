from core.modules import MenuItem, ModuleManifest, ModulePermission
from core.roles import Role

manifest = ModuleManifest(
    key="orders",
    name="Orders",
    version="0.2.0",
    description=(
        "Quotes, sales orders, invoices and payments; purchase orders and bills. "
        "Takes stock in and out when Inventory is on."
    ),
    depends_on=("contacts",),
    menus=(MenuItem("Orders", "orders:index", "view_orders"),),
    permissions=(
        ModulePermission("view_orders", "Can view orders", Role.STAFF),
        ModulePermission("manage_orders", "Can create and change orders", Role.MANAGER),
        ModulePermission("record_payments", "Can record and remove payments", Role.MANAGER),
        ModulePermission("manage_order_settings", "Can change tax rates and numbering", Role.OWNER),
    ),
    dashboard_widget="orders/_widget.html",
)
