from core.modules import MenuItem, ModuleManifest, ModulePermission
from core.roles import Role

manifest = ModuleManifest(
    key="crm",
    name="CRM",
    version="0.1.0",
    description="Leads, deals and follow-ups.",
    depends_on=("contacts",),
    menus=(MenuItem("CRM", "crm:index", "view_crm"),),
    permissions=(
        ModulePermission("view_crm", "Can view CRM", Role.STAFF),
        ModulePermission("manage_crm", "Can manage leads and deals", Role.MANAGER),
    ),
)
