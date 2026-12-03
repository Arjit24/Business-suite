"""Move uploads from this computer's media folder into the database (team mode)."""

from django.core.management.base import BaseCommand, CommandError

from core import storage


class Command(BaseCommand):
    help = (
        "Move the files in this computer's media folder into the database, so every "
        "computer in a team can open them. Only in team mode (Postgres)."
    )

    def handle(self, *args, **options):
        if not storage.in_database():
            raise CommandError("Files are kept on this computer, not in the database.")
        result = storage.move_local_files_to_database()
        self.stdout.write(f"Moved {len(result['moved'])} file(s) into the database.")
        if result["already"]:
            self.stdout.write(f"{len(result['already'])} were already there.")
        for name in result["too_large"]:
            self.stderr.write(f"Left on this computer (over 10 MB): {name}")
