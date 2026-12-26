from core.modules import MenuItem, ModuleManifest, ModulePermission
from core.roles import Role

manifest = ModuleManifest(
    key="orders",
    name="Orders",
    version="0.3.0",
    description=(
        "Quotes, sales orders, invoices, payments and credit notes; purchase orders and bills. "
        "Takes stock in and out when Inventory is on."
    ),
    depends_on=("contacts",),
    menus=(
        MenuItem(
            "Sales",
            "orders:list",
            "view_orders",
            icon="receipt",
            url_args=("invoices",),
            children=(
                MenuItem("Quotes", "orders:list", url_args=("quotes",)),
                MenuItem("Sales orders", "orders:list", url_args=("sales-orders",)),
                MenuItem("Invoices", "orders:list", url_args=("invoices",)),
                MenuItem("Credit notes", "orders:list", url_args=("credit-notes",)),
                MenuItem("Recurring", "orders:recurring"),
                MenuItem("Taxes and numbering", "orders:tax_rates", "manage_order_settings"),
            ),
        ),
        MenuItem(
            "Purchases",
            "orders:list",
            "view_orders",
            icon="shopping-cart",
            tone="purchases",
            url_args=("purchase-orders",),
            children=(
                MenuItem("Purchase orders", "orders:list", url_args=("purchase-orders",)),
                MenuItem("Bills", "orders:list", url_args=("bills",)),
            ),
        ),
    ),
    permissions=(
        ModulePermission("view_orders", "Can view orders", Role.STAFF),
        ModulePermission("manage_orders", "Can create and change orders", Role.MANAGER),
        ModulePermission("record_payments", "Can record and remove payments", Role.MANAGER),
        ModulePermission("manage_order_settings", "Can change tax rates and numbering", Role.OWNER),
    ),
    dashboard_widget="orders/_widget.html",
    hooks={
        "guide.steps": "modules.orders.guide.steps",
        "daily.tasks": "modules.orders.daily.run",
        "form.extra_fields": "modules.orders.product_tax.extra_fields",
        "page.extra_rows": "modules.orders.product_tax.extra_rows",
    },
    dashboard_section="sales",
    dashboard_stats="orders/_stats.html",
    quick_actions=(
        MenuItem("New invoice", "orders:create", "manage_orders", "receipt", ("invoices",)),
        MenuItem("New quote", "orders:create", "manage_orders", "file-text", ("quotes",)),
        MenuItem(
            "New purchase order",
            "orders:create",
            "manage_orders",
            "truck",
            ("purchase-orders",),
            tone="purchases",
        ),
    ),
)
