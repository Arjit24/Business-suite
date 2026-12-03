"""Database access to contacts (core.db_access). Other modules that show or
make contacts declare that in their own db_access.py with these helpers."""

from core.db_access import grant, read

CONTACT = "contacts.Contact"


def reading_contacts(to):
    return read(to, CONTACT)


def adding_contacts(to):
    """Making a contact (and changing it), as `contacts.services.create_contact` does."""
    return grant(to, ["SELECT", "INSERT", "UPDATE"], CONTACT)


grants = [
    reading_contacts("contacts.view_contacts"),
    adding_contacts("contacts.manage_contacts"),
    grant("contacts.delete_contacts", ["SELECT", "DELETE"], CONTACT),
]
