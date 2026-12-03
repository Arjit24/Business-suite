"""Uploaded files kept in the database, for team mode.

When every install shares one Postgres database, a receipt photographed on
one computer has to be readable on the others, so the bytes live here
instead of in the local media folder. `core.storage` decides which is used.
"""

from django.db import models

from core.models import Audited, BaseModel


class StoredFile(Audited, BaseModel):
    """One uploaded file: its storage name (e.g. expenses/2026/11/ab12….pdf) and bytes."""

    name = models.CharField(max_length=255, unique=True)
    content_type = models.CharField(max_length=100, blank=True)
    size = models.PositiveBigIntegerField()
    sha256 = models.CharField(max_length=64, db_index=True)
    data = models.BinaryField()

    # The audit log records which file changed, never its contents.
    audit_exclude = frozenset({"data"})

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name
