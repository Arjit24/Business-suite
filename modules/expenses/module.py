from core.modules import MenuItem, ModuleManifest, ModulePermission
from core.roles import Role

manifest = ModuleManifest(
    key="expenses",
    name="Expenses",
    version="0.1.0",
    description=(
        "What the business spends, by category, with receipts attached and totals per "
        "month. Expenses for a customer go on their invoice when Orders is on."
    ),
    depends_on=("contacts",),
    menus=(
        MenuItem(
            "Expenses",
            "expenses:index",
            "record_expenses",
            icon="wallet",
            children=(
                MenuItem("All expenses", "expenses:index"),
                MenuItem("To invoice", "expenses:to_invoice", "manage_expenses"),
                MenuItem("Categories", "expenses:categories", "manage_expenses"),
            ),
        ),
    ),
    permissions=(
        ModulePermission("record_expenses", "Can record expenses and see their own", Role.STAFF),
        ModulePermission("view_expenses", "Can see everyone's expenses", Role.MANAGER),
        ModulePermission(
            "manage_expenses", "Can change any expense and invoice them", Role.MANAGER
        ),
    ),
    dashboard_section="operations",
    dashboard_stats="expenses/_stats.html",
    quick_actions=(MenuItem("Add expense", "expenses:create", "record_expenses", "wallet"),),
    hooks={"guide.steps": "modules.expenses.guide.steps"},
)
