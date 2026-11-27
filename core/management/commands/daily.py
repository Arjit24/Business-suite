"""Run the once-a-day jobs: recurring invoices, payment and follow-up reminders.

python manage.py daily           today's jobs, if they haven't run today
python manage.py daily --force   run them again now

The desktop app runs these by itself. On a server, run this from cron, e.g.
    15 7 * * *  cd /app && python manage.py daily
"""

from django.core.management.base import BaseCommand

from core import daily


class Command(BaseCommand):
    help = "Run the once-a-day jobs (recurring invoices, reminders)."

    def add_arguments(self, parser):
        parser.add_argument("--force", action="store_true", help="run even if done today")

    def handle(self, *args, force=False, **options):
        done = daily.run(force=force)
        if done is None:
            self.stdout.write("Already done today.")
        else:
            for line in done or ["Nothing to do."]:
                self.stdout.write(line)
