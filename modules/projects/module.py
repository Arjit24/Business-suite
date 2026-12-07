from core.modules import MenuItem, ModuleManifest, ModulePermission
from core.roles import Role

manifest = ModuleManifest(
    key="projects",
    name="Projects",
    version="0.2.0",
    description=(
        "Projects, tasks on a board, and time tracking with a timer and weekly timesheets. "
        "Billable hours become invoices when Orders is on."
    ),
    depends_on=("contacts",),
    menus=(
        MenuItem(
            "Projects",
            "projects:index",
            "view_projects",
            icon="folder-kanban",
            children=(
                MenuItem("All projects", "projects:index"),
                MenuItem("Task board", "projects:board"),
                MenuItem("My tasks", "projects:my_tasks"),
                MenuItem("Timesheet", "projects:timesheet", "log_time"),
            ),
        ),
    ),
    permissions=(
        ModulePermission("view_projects", "Can view projects", Role.STAFF),
        ModulePermission("manage_tasks", "Can add and change tasks", Role.STAFF),
        ModulePermission("log_time", "Can log their own time", Role.STAFF),
        ModulePermission("manage_projects", "Can manage projects and tasks", Role.MANAGER),
        ModulePermission("invoice_time", "Can put billable time on invoices", Role.MANAGER),
    ),
    dashboard_widget="projects/_widget.html",
    dashboard_section="operations",
    dashboard_stats="projects/_stats.html",
    quick_actions=(
        MenuItem("New project", "projects:project_create", "manage_projects", "folder-kanban"),
        MenuItem("Log time", "projects:time_create", "log_time", "clock"),
    ),
    hooks={"guide.steps": "modules.projects.guide.steps"},
)
