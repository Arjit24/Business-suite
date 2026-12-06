from core.modules import MenuItem, ModuleManifest, ModulePermission
from core.roles import Role

manifest = ModuleManifest(
    key="contacts",
    name="Contacts",
    version="0.1.0",
    description="People and companies you work with: customers, vendors and leads.",
    menus=(
        MenuItem(
            "Contacts",
            "contacts:index",
            "view_contacts",
            icon="users",
            children=(
                MenuItem("All contacts", "contacts:index"),
                MenuItem("Import", "contacts:import", "manage_contacts"),
            ),
        ),
    ),
    permissions=(
        ModulePermission("view_contacts", "Can view contacts", Role.STAFF),
        ModulePermission("manage_contacts", "Can add and change contacts", Role.STAFF),
        ModulePermission("delete_contacts", "Can delete contacts", Role.MANAGER),
    ),
    quick_actions=(MenuItem("Add contact", "contacts:create", "manage_contacts", "contact"),),
    hooks={"guide.steps": "contacts.guide.steps"},
)
