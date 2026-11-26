from core.modules import MenuItem, ModuleManifest

manifest = ModuleManifest(
    key="projects",
    name="Projects",
    version="0.1.0",
    description="Projects, tasks and time tracking.",
    menus=(MenuItem("Projects", "projects:index", "view_projects"),),
    permissions=(
        ("view_projects", "Can view projects"),
        ("manage_projects", "Can manage projects and tasks"),
    ),
)
