from core.modules import MenuItem, ModuleManifest, ModulePermission
from core.roles import Role

manifest = ModuleManifest(
    key="projects",
    name="Projects",
    version="0.1.0",
    description="Projects, tasks and time tracking.",
    menus=(MenuItem("Projects", "projects:index", "view_projects", icon="folder-kanban"),),
    permissions=(
        ModulePermission("view_projects", "Can view projects", Role.STAFF),
        ModulePermission("manage_projects", "Can manage projects and tasks", Role.MANAGER),
    ),
)
