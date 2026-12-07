from core.modules import MenuItem, ModuleManifest, ModulePermission
from core.roles import Role

manifest = ModuleManifest(
    key="appointments",
    name="Appointments",
    version="0.1.0",
    description=(
        "A calendar of appointments, your opening hours, and a booking page where "
        "customers pick a free time themselves. Appointments go on invoices when Orders is on."
    ),
    depends_on=("contacts",),
    menus=(
        MenuItem(
            "Appointments",
            "appointments:index",
            "view_appointments",
            icon="calendar",
            children=(
                MenuItem("Calendar", "appointments:index"),
                MenuItem("Services", "appointments:services", "manage_appointments"),
                MenuItem("Opening hours", "appointments:hours", "manage_appointments"),
                MenuItem("Booking page", "appointments:settings", "manage_appointments"),
            ),
        ),
    ),
    permissions=(
        ModulePermission("view_appointments", "Can see the appointment calendar", Role.STAFF),
        ModulePermission("book_appointments", "Can add and change appointments", Role.STAFF),
        ModulePermission(
            "manage_appointments",
            "Can set services, hours and the booking page, and invoice appointments",
            Role.MANAGER,
        ),
    ),
    dashboard_section="operations",
    dashboard_stats="appointments/_stats.html",
    dashboard_widget="appointments/_widget.html",
    quick_actions=(
        MenuItem("New appointment", "appointments:create", "book_appointments", "calendar-check"),
    ),
    hooks={
        "guide.steps": "modules.appointments.guide.steps",
        "page.extra_rows": "modules.appointments.services.contact_rows",
    },
)
