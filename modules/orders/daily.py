"""Orders' once-a-day jobs (hook "daily.tasks")."""

from modules.orders import emails


def run() -> list[str]:
    return emails.send_reminders()
