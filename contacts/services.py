"""The way other modules work with contacts. Don't import contacts.models elsewhere.

Every function validates before saving, and every change is audited (Contact
is an Audited model).
"""

from django.db import transaction
from django.db.models import Q, QuerySet

from contacts.models import Contact

KINDS = tuple(Contact.Kind.values)  # ("person", "company")
ROLES = ("customer", "vendor", "lead")


def get_contact(contact_id) -> Contact | None:
    return Contact.objects.select_related("company").filter(pk=contact_id).first()


def search_contacts(query: str = "", *, kind: str = "", role: str = "") -> QuerySet:
    """Contacts matching `query` in name, email or phone, optionally by kind and role."""
    contacts = Contact.objects.select_related("company")
    query = query.strip()
    if query:
        contacts = contacts.filter(
            Q(name__icontains=query) | Q(email__icontains=query) | Q(phone__icontains=query)
        )
    if kind in KINDS:
        contacts = contacts.filter(kind=kind)
    if role in ROLES:
        contacts = contacts.filter(**{f"is_{role}": True})
    return contacts


def customers() -> QuerySet:
    return search_contacts(role="customer")


def vendors() -> QuerySet:
    return search_contacts(role="vendor")


def create_contact(**fields) -> Contact:
    contact = Contact(**fields)
    contact.full_clean()
    contact.save()
    return contact


def update_contact(contact: Contact, **fields) -> Contact:
    for name, value in fields.items():
        setattr(contact, name, value)
    contact.full_clean()
    contact.save()
    return contact


@transaction.atomic
def delete_contact(contact: Contact) -> None:
    """Delete a contact. People at a deleted company stay, with no company."""
    for person in contact.people.all():
        person.company = None
        person.save()  # one audited update each
    contact.delete()
