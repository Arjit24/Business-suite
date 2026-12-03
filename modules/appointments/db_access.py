"""Database access to appointments (core.db_access). The public booking page
has no database login in team mode (only the gate), so nothing here is for it."""

from contacts.db_access import adding_contacts, reading_contacts
from core.db_access import grant, read, write
from modules.orders.db_access import making_documents

ALL = (
    "appointments.Service",
    "appointments.OpeningHours",
    "appointments.TimeOff",
    "appointments.BookingSettings",
    "appointments.Appointment",
)

grants = [
    read("appointments.view_appointments", *ALL),
    reading_contacts("appointments.view_appointments"),
    grant(
        "appointments.book_appointments",
        ["SELECT", "INSERT", "UPDATE"],
        "appointments.Appointment",
    ),
    read("appointments.book_appointments", *ALL),
    # The settings row is made on first use (one row only: `singleton`).
    grant("appointments.view_appointments", ["INSERT"], "appointments.BookingSettings"),
    # A new customer can be added while booking.
    adding_contacts("appointments.book_appointments"),
    write("appointments.manage_appointments", *ALL),
    *making_documents("appointments.manage_appointments"),
]
