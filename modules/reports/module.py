from core.modules import MenuItem, ModuleManifest, ModulePermission
from core.roles import Role

manifest = ModuleManifest(
    key="reports",
    name="Reports",
    version="0.1.0",
    description=(
        "Sales, purchases, expenses, an estimated profit, stock value and hours for any "
        "period, with charts and CSV downloads. Uses whichever modules are on."
    ),
    menus=(MenuItem("Reports", "reports:index", "view_reports", icon="chart-column"),),
    permissions=(ModulePermission("view_reports", "Can see reports", Role.MANAGER),),
    dashboard_section="overview",
    dashboard_order=0,
    dashboard_stats="reports/_stats.html",
    dashboard_widget="reports/_widget.html",
)
