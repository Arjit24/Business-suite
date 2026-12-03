"""Database access to CRM (core.db_access)."""

from contacts.db_access import adding_contacts, reading_contacts
from core.db_access import grant, read, write
from modules.orders.db_access import making_documents

ALL = ("crm.Stage", "crm.Deal", "crm.Activity")

grants = [
    read("crm.view_crm", *ALL),
    reading_contacts("crm.view_crm"),
    grant("crm.manage_crm", ["SELECT", "INSERT", "UPDATE"], "crm.Deal"),
    write("crm.manage_crm", "crm.Activity"),
    adding_contacts("crm.manage_crm"),
    # A deal's quote, when Orders is on.
    *making_documents("crm.manage_crm"),
    write("crm.manage_pipeline", "crm.Stage", "crm.Deal"),
]
