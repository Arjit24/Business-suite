from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from core.models import User


@admin.register(User)
class SuiteUserAdmin(UserAdmin):
    readonly_fields = ("id", "created_at", "updated_at", "last_login", "date_joined")
