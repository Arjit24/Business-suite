from django.db import models

from core.models import BaseModel


class Change(BaseModel):
    """One row change, written by the `dbaudit_log` trigger (Postgres only).

    The table is made by this app's migration, not by Django (`managed =
    False`), so it exists only on Postgres, a flush or a backup restore never
    empties it, and backups don't carry it. Insert-only: a trigger refuses
    updates, deletes and truncates, and staff logins get no rights on it (the
    trigger function writes it as the owner).
    """

    class Action(models.TextChoices):
        INSERT = "insert", "Added"
        UPDATE = "update", "Changed"
        DELETE = "delete", "Deleted"

    table_name = models.CharField(max_length=127)  # schema.table outside ours
    row_id = models.CharField(max_length=64, blank=True)
    action = models.CharField(max_length=6, choices=Action.choices)
    changed_columns = models.JSONField(default=list)  # updates only
    # The database login that made the change (Postgres `session_user`: inside
    # the owner-run trigger function `current_user` is always the owner).
    db_user = models.CharField(max_length=63)
    # Rows written in one database transaction share this, so a change can
    # be matched with the app's audit entry written alongside it.
    transaction_id = models.BigIntegerField(db_index=True)

    class Meta:
        managed = False
        db_table = "dbaudit_change"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.db_user} {self.action} {self.table_name} {self.row_id}"
