"""CRM's once-a-day job (hook "daily.tasks"): email each person the
follow-ups due today or earlier, if the Owner switched it on in Settings → Email."""

from collections import defaultdict

from django.template.loader import render_to_string
from django.utils import timezone

from core import mailer
from core.models import BusinessProfile
from modules.crm import services


def run() -> list[str]:
    if not (mailer.is_set_up() and mailer.load().get("followups")):
        return []
    end_of_today = timezone.localtime().replace(hour=23, minute=59, second=59)
    due = services.follow_ups().filter(due_at__lte=end_of_today, assigned_to__isnull=False)
    by_person = defaultdict(list)
    for activity in due:
        if activity.assigned_to.is_active and activity.assigned_to.email:
            by_person[activity.assigned_to].append(activity)
    done = []
    business = BusinessProfile.get().name
    for person, items in by_person.items():
        try:
            sent = mailer.send(
                to=[person.email],
                subject=f"{len(items)} follow-up{'s' if len(items) != 1 else ''} due today",
                body=render_to_string(
                    "crm/email/followups.txt",
                    {"person": person, "items": items, "business": business, "now": timezone.now()},
                ),
            )
        except mailer.MailError as error:
            done.append(f"Couldn't email {person.get_username()} their follow-ups: {error}")
            continue
        done.append(
            f"Emailed {person.get_username()} {len(items)} follow-up(s)"
            + ("" if sent else " (waiting for an Owner's computer to send it)")
        )
    return done
