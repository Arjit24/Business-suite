from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from core.models import AuditEntry, User


@admin.register(User)
class SuiteUserAdmin(UserAdmin):
    readonly_fields = ("id", "created_at", "updated_at", "last_login", "date_joined")


@admin.register(AuditEntry)
class AuditEntryAdmin(admin.ModelAdmin):
    """Read-only: the audit log can be looked at, never edited."""

    list_display = ("created_at", "actor_label", "action", "object_type", "object_label")
    list_filter = ("action", "object_type")
    search_fields = ("actor_label", "object_label", "object_id")
    date_hierarchy = "created_at"

    def get_readonly_fields(self, request, obj=None):
        return [f.name for f in self.model._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
