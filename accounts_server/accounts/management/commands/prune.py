from django.core.management.base import BaseCommand

from accounts import services


class Command(BaseCommand):
    help = "Delete used-up challenges and old failed-attempt counters (run daily)."

    def handle(self, *args, **options):
        challenges, attempts = services.prune()
        self.stdout.write(f"Deleted {challenges} challenges and {attempts} attempt counters.")
