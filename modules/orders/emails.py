"""Emailing documents and reminding customers of overdue invoices.

Mail goes through core.mailer (the Owner's mail server). Orders never reads
the contacts tables: the address comes from contacts.services.
"""

from datetime import timedelta

from django.db.models import Q
from django.template.loader import render_to_string
from django.utils import timezone

from contacts import services as contacts
from core import mailer
from core.models import BusinessProfile
from modules.orders import pdf
from modules.orders.models import NUMBERED_ON_ISSUE, Document, Kind, Status

KIND_NAMES = {
    Kind.QUOTE: "quote",
    Kind.ORDER: "order confirmation",
    Kind.INVOICE: "invoice",
    Kind.CREDIT_NOTE: "credit note",
    Kind.PURCHASE_ORDER: "purchase order",
    Kind.BILL: "bill",
}


class EmailError(ValueError):
    """The document can't be emailed; the message says why."""


def contact_email(document: Document) -> str:
    contact = contacts.get_contact(document.contact_id)
    return contact.email if contact and contact.email else ""


def can_email(document: Document) -> str:
    """ "" if the document can be emailed, else why not."""
    if document.kind == Kind.BILL:
        return "Bills come from suppliers; there's nothing to send."
    if document.kind in NUMBERED_ON_ISSUE and document.status == Status.DRAFT:
        return f"Issue the {KIND_NAMES[document.kind]} first, so its number and amounts are final."
    if document.status in (Status.VOID, Status.CANCELLED):
        return "It's been cancelled or voided."
    return ""


def defaults(document: Document) -> dict:
    """The address, subject and message to start from."""
    profile = BusinessProfile.get()
    context = {"document": document, "business": profile, "what": KIND_NAMES[document.kind]}
    return {
        "to": contact_email(document),
        "subject": (
            f"{KIND_NAMES[document.kind].capitalize()} {document.number} from {profile.name}"
        ),
        "message": render_to_string("orders/email/document.txt", context),
    }


def send_document(document: Document, *, to, subject, message, user=None) -> bool:
    """Email the document as a PDF. A draft quote or purchase order is then
    marked as sent. Returns False when the email waits for an Owner's
    computer to send it (team mode, core.mailer)."""
    reason = can_email(document)
    if reason:
        raise EmailError(reason)
    attachment = (document.file_name, pdf.render(document), "application/pdf")
    try:
        sent = mailer.send(
            to=mailer.clean_addresses(to),
            subject=subject,
            body=message,
            attachments=[attachment],
            about=document,
            user=user,
        )
    except mailer.MailError as error:
        raise EmailError(str(error)) from error
    Document.objects.filter(pk=document.pk).update(emailed_at=timezone.now())
    if document.status == Status.DRAFT and document.kind in (Kind.QUOTE, Kind.PURCHASE_ORDER):
        from modules.orders import services

        services.mark_sent(document)
    return sent


def overdue_to_remind(every_days: int):
    """Overdue invoices whose customer hasn't been reminded in `every_days`."""
    from modules.orders import services

    cutoff = timezone.now() - timedelta(days=every_days)
    return services.documents(Kind.INVOICE, status="overdue").filter(
        Q(reminded_at__isnull=True) | Q(reminded_at__lt=cutoff)
    )


def send_reminders() -> list[str]:
    """The daily job: one reminder per overdue invoice, every N days (Settings
    → Email). Invoices whose customer has no email address are skipped."""
    config = mailer.load()
    every = int(config.get("overdue_days") or 0)
    if not every or not mailer.is_set_up():
        return []
    profile = BusinessProfile.get()
    done = []
    for document in overdue_to_remind(every):
        address = contact_email(document)
        if not address:
            continue
        context = {
            "document": document,
            "business": profile,
            "days": (timezone.localdate() - document.due_date).days,
        }
        try:
            sent = mailer.send(
                to=[address],
                subject=f"Reminder: invoice {document.number} is overdue",
                body=render_to_string("orders/email/reminder.txt", context),
                attachments=[(document.file_name, pdf.render(document), "application/pdf")],
                about=document,
            )
        except mailer.MailError as error:
            done.append(f"Couldn't remind {document.contact_name} about {document.number}: {error}")
            continue
        Document.objects.filter(pk=document.pk).update(reminded_at=timezone.now())
        done.append(
            f"Reminded {document.contact_name} about {document.number}"
            + ("" if sent else " (waiting for an Owner's computer to send it)")
        )
    return done
