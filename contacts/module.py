from core.modules import MenuItem, ModuleManifest

manifest = ModuleManifest(
    key="contacts",
    name="Contacts",
    version="0.1.0",
    description="People and companies you work with: customers, vendors and leads.",
    menus=(MenuItem("Contacts", "contacts:index", "view_contacts"),),
    permissions=(
        ("view_contacts", "Can view contacts"),
        ("manage_contacts", "Can add, change and delete contacts"),
    ),
)
