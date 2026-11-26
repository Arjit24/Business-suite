"""Import contacts from CSV or Excel (see core.imports)."""

from contacts.models import Contact
from core.imports import Column, RowError, boolean, text


def kind(value) -> str:
    raw = text(value).lower()
    if raw in ("", "person", "individual", "people"):
        return Contact.Kind.PERSON if raw else ""
    if raw in ("company", "business", "organisation", "organization"):
        return Contact.Kind.COMPANY
    raise RowError(f"“{text(value)}” should be person or company.")


COLUMNS = [
    Column("name", required=True, example="Acme Traders"),
    Column(
        "kind",
        kind,
        aliases=("type",),
        example="company",
        help="person or company. Empty: company if the row has no company column value, "
        "otherwise person.",
    ),
    Column(
        "company",
        example="",
        help="For people: the company's name (in the system or earlier in this file).",
    ),
    Column("email", example="sales@acme.example"),
    Column("phone", example="+1 555 0100"),
    Column("customer", boolean, aliases=("is customer", "is_customer"), example="yes"),
    Column("vendor", boolean, aliases=("supplier", "is vendor", "is_vendor"), example="no"),
    Column("lead", boolean, aliases=("is lead", "is_lead"), example="no"),
    Column("address_line1", aliases=("address", "address 1"), example="12 Market St"),
    Column("address_line2", aliases=("address 2",)),
    Column("city", example="Springfield"),
    Column("region", aliases=("state", "county", "province")),
    Column("postal_code", aliases=("zip", "postcode", "pin")),
    Column("country", example="US", help="Two-letter code."),
    Column("notes"),
]
TEXT_FIELDS = [
    "email",
    "phone",
    "address_line1",
    "address_line2",
    "city",
    "region",
    "postal_code",
    "country",
    "notes",
]


def save_contact(values) -> str:
    company = None
    if values.get("company"):
        company = Contact.objects.filter(
            kind=Contact.Kind.COMPANY, name__iexact=values["company"]
        ).first()
        if company is None:
            raise RowError(f"No company called {values['company']}.")
    contact_kind = values.get("kind") or (Contact.Kind.PERSON if company else Contact.Kind.COMPANY)
    contact = Contact.objects.filter(kind=contact_kind, name__iexact=values["name"]).first()
    created = contact is None
    if created:
        contact = Contact(kind=contact_kind, name=values["name"])
    changed = created
    for name in TEXT_FIELDS:
        value = values.get(name) or ""
        if name == "country":
            value = value.upper()
        if value and getattr(contact, name) != value:
            setattr(contact, name, value)
            changed = True
    for column, field in (
        ("customer", "is_customer"),
        ("vendor", "is_vendor"),
        ("lead", "is_lead"),
    ):
        if values.get(column) is not None and getattr(contact, field) != values[column]:
            setattr(contact, field, values[column])
            changed = True
    if company and contact.company_id != company.pk:
        contact.company = company
        changed = True
    if not changed:
        return "skipped"
    contact.full_clean()
    contact.save()
    return "created" if created else "updated"
