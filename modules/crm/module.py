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
    menus=(
        MenuItem(
            "CRM",
            "crm:index",
            "view_crm",
            icon="handshake",
            children=(
                MenuItem("Pipeline", "crm:board"),
                MenuItem("Funnel", "crm:funnel"),
                MenuItem("Deals", "crm:deals"),
                MenuItem("Leads", "crm:leads"),
                MenuItem("Follow-ups", "crm:follow_ups"),
                MenuItem("Stages", "crm:stages", "manage_pipeline"),
            ),
        ),
    ),
    permissions=(
        ModulePermission("view_crm", "Can view CRM", Role.STAFF),
        ModulePermission("manage_crm", "Can manage leads, deals and activities", Role.STAFF),
        ModulePermission("manage_pipeline", "Can change stages and delete deals", Role.MANAGER),
    ),
    dashboard_widget="crm/_widget.html",
    hooks={"guide.steps": "modules.crm.guide.steps", "daily.tasks": "modules.crm.daily.run"},
    dashboard_section="sales",
    dashboard_stats="crm/_stats.html",
    quick_actions=(MenuItem("Add lead", "crm:lead_create", "manage_crm", "user-plus"),),
)
