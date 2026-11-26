from core.modules import MenuItem, ModuleManifest

manifest = ModuleManifest(
    key="crm",
    name="CRM",
    version="0.1.0",
    description="Leads, deals and follow-ups.",
    depends_on=("contacts",),
    menus=(MenuItem("CRM", "crm:index", "view_crm"),),
    permissions=(
        ("view_crm", "Can view CRM"),
        ("manage_crm", "Can manage leads and deals"),
    ),
)
