"""Apply team mode's database grants (core.db_grants) now. Runs by itself
after every `migrate`; use this after changing a role's permissions by hand.
Needs the database owner's connection; does nothing outside a team database."""

from django.core.management.base import BaseCommand

from core import db_grants


class Command(BaseCommand):
    help = "Apply team mode's database grants from the db_access declarations."

    def handle(self, *args, **options):
        if db_grants.apply():
            self.stdout.write("Database grants applied.")
        else:
            self.stdout.write("Not a team database: nothing to do.")
