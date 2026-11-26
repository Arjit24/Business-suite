from core.modules import MenuItem, ModuleManifest, ModulePermission
from core.roles import Role

manifest = ModuleManifest(
    key="crm",
    name="CRM",
    version="0.2.0",
    description=(
        "Leads, a deals pipeline board, calls, meetings and follow-ups. "
        "Won deals become quotes when Orders is on."
    ),
    depends_on=("contacts",),
    menus=(MenuItem("CRM", "crm:index", "view_crm"),),
    permissions=(
        ModulePermission("view_crm", "Can view CRM", Role.STAFF),
        ModulePermission("manage_crm", "Can manage leads, deals and activities", Role.STAFF),
        ModulePermission("manage_pipeline", "Can change stages and delete deals", Role.MANAGER),
    ),
    dashboard_widget="crm/_widget.html",
)
