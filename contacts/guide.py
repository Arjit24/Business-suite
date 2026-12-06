"""Contacts' steps in the getting-started guide (the "guide.steps" hook)."""

from core.hooks import GuideStep


def steps():
    from contacts.models import Contact

    return [
        GuideStep(
            key="contacts.first",
            title="Add your customers and vendors",
            text="Everyone you sell to or buy from. Quotes, invoices and deals all start "
            "from a contact.",
            url_name="contacts:create",
            action="Add a contact",
            also=("or import a spreadsheet", "contacts:import"),
            done=lambda: Contact.objects.exists(),
            order=30,
            icon="contact",
            permission="contacts.manage_contacts",
        )
    ]
