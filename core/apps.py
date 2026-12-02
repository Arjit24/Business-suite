from django.apps import AppConfig
from django.db.models.signals import post_migrate


class CoreConfig(AppConfig):
    name = "core"
    verbose_name = "Core"

    def ready(self):
        from core import audit, checks, request_cache  # noqa: F401  (registers signals and checks)
        from core.modules import on_post_migrate

        post_migrate.connect(on_post_migrate, dispatch_uid="core.modules.sync_permissions")
