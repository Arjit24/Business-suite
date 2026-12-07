from core.modules import MenuItem, ModuleManifest, ModulePermission
from core.roles import Role

manifest = ModuleManifest(
    key="leave",
    name="Leave",
    version="0.1.0",
    description=(
        "Holiday and sick leave: requests, approval by a Manager or the person's own "
        "manager, days left each year, public holidays and who's off when."
    ),
    depends_on=("people",),
    menus=(
        MenuItem(
            "Leave",
            "leave:index",
            "request_leave",
            icon="calendar-check",
            children=(
                MenuItem("My leave", "leave:index"),
                MenuItem("Who's off", "leave:team"),
                MenuItem("To approve", "leave:approvals"),
                MenuItem("Days left", "leave:balances", "approve_leave"),
                MenuItem("Settings", "leave:settings", "manage_leave"),
            ),
        ),
    ),
    permissions=(
        ModulePermission("request_leave", "Can ask for leave and see who's off", Role.STAFF),
        ModulePermission(
            "approve_leave", "Can approve anyone's leave and see everyone's days", Role.MANAGER
        ),
        ModulePermission(
            "manage_leave", "Can set kinds of leave, holidays and allowances", Role.MANAGER
        ),
    ),
    dashboard_section="team",
    dashboard_stats="leave/_stats.html",
    dashboard_widget="leave/_widget.html",
    quick_actions=(MenuItem("Ask for leave", "leave:create", "request_leave", "calendar"),),
    hooks={"page.extra_rows": "modules.leave.services.employee_rows"},
)
