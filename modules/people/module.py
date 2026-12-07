from core.modules import MenuItem, ModuleManifest, ModulePermission
from core.roles import Role

manifest = ModuleManifest(
    key="people",
    name="People",
    version="0.1.0",
    description=(
        "A staff directory with job titles, departments and who reports to whom, plus "
        "private details and documents (contracts, IDs) that only Managers see."
    ),
    menus=(
        MenuItem(
            "People",
            "people:index",
            "view_directory",
            icon="users",
            children=(
                MenuItem("Directory", "people:index"),
                MenuItem("My record", "people:me"),
                MenuItem("Departments", "people:departments", "manage_people"),
            ),
        ),
    ),
    permissions=(
        ModulePermission("view_directory", "Can see the staff directory", Role.STAFF),
        ModulePermission(
            "manage_people", "Can add and change staff records and documents", Role.MANAGER
        ),
    ),
    dashboard_section="team",
    dashboard_stats="people/_stats.html",
    hooks={"guide.steps": "modules.people.guide.steps", "keys.sync": "modules.people.hr.sync"},
    quick_actions=(MenuItem("Add employee", "people:create", "manage_people", "user-plus"),),
)
