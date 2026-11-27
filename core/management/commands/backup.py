"""Save a backup into the backup folder (for servers, cron and Docker).

python manage.py backup                  a backup now, keeping the newest automatic ones
python manage.py backup --if-due         only if the last automatic one is over a day old
python manage.py backup --before-update  a copy of the SQLite file if migrations are pending
"""

from django.core.management.base import BaseCommand
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from core import backup


class Command(BaseCommand):
    help = "Save a backup into the backup folder."

    def add_arguments(self, parser):
        parser.add_argument("--if-due", action="store_true", help="only if a day has passed")
        parser.add_argument(
            "--before-update", action="store_true", help="only if migrations are waiting"
        )

    def handle(self, *args, if_due=False, before_update=False, **options):
        if before_update:
            executor = MigrationExecutor(connection)
            if not executor.migration_plan(executor.loader.graph.leaf_nodes()):
                return
            path = backup.snapshot_before_update()
            if path is None:
                self.stdout.write("No SQLite database to copy; back up Postgres with pg_dump.")
                return
        else:
            path = backup.auto_backup(force=not if_due)
        if path:
            self.stdout.write(f"Saved {path}")
