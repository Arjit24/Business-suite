from django.apps import AppConfig
from django.core.checks import Error, Tags, register
from django.db.models.signals import post_migrate


def _install_triggers(sender, using="default", **kwargs):
    from dbaudit import install

    install.install(using)


def check_triggers(app_configs=None, databases=None, **kwargs):
    """dbaudit.E001: an Orvel table has no change-log trigger (Postgres)."""
    from dbaudit import install

    errors = []
    for alias in databases or ():
        for table in install.missing(alias):
            errors.append(
                Error(
                    f"Table {table} has no database change-log trigger.",
                    hint="Run manage.py migrate; it adds the trigger to every table.",
                    id="dbaudit.E001",
                )
            )
    return errors


class DbauditConfig(AppConfig):
    name = "dbaudit"
    verbose_name = "Database change log"

    def ready(self):
        # Sent once per app after every migrate; this app's signal is enough.
        post_migrate.connect(_install_triggers, sender=self, dispatch_uid="dbaudit.install")
        register(check_triggers, Tags.database)
