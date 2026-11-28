"""Orders' once-a-day jobs (hook "daily.tasks")."""

from modules.orders import emails, recurring


def run() -> list[str]:
    # New invoices first, so today's reminders know about them.
    return recurring.run() + emails.send_reminders()
