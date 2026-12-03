from django.apps import AppConfig
from django.db.models.signals import post_migrate


class CoreConfig(AppConfig):
    name = "core"
    verbose_name = "Core"

    def ready(self):
        from core import audit, checks, db_access, request_cache  # noqa: F401  (signals, checks)
        from core.db_grants import on_post_migrate as apply_grants
        from core.modules import on_post_migrate

        post_migrate.connect(on_post_migrate, dispatch_uid="core.modules.sync_permissions")
        post_migrate.connect(apply_grants, dispatch_uid="core.db_grants.apply")

        from django.contrib.auth.signals import user_logged_out

        from core.team_login import on_logout

        user_logged_out.connect(on_logout, dispatch_uid="core.team_login.on_logout")

        from core.user_keys import on_logout as forget_keys

        user_logged_out.connect(forget_keys, dispatch_uid="core.user_keys.on_logout")
