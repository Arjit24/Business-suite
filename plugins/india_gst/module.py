from core.modules import MenuItem, ModuleManifest, ModulePermission
from core.roles import Role

HOOKS = "plugins.india_gst.services"

manifest = ModuleManifest(
    key="india_gst",
    name="India GST",
    version="0.1.0",
    kind="plugin",
    description=(
        "GSTIN and state for the business and contacts, HSN/SAC codes on products, "
        "CGST + SGST or IGST worked out from the place of supply, and tax invoices "
        "with the amount in words."
    ),
    depends_on=("contacts", "orders"),
    menus=(MenuItem("India GST", "india_gst:index", "manage_gst", icon="percent"),),
    permissions=(ModulePermission("manage_gst", "Can change GST settings", Role.OWNER),),
    hooks={
        "form.extra_fields": f"{HOOKS}.extra_fields",
        "page.extra_rows": f"{HOOKS}.extra_rows",
        "orders.document_taxes": f"{HOOKS}.split_taxes",
        "orders.pdf": f"{HOOKS}.pdf_extras",
    },
)
