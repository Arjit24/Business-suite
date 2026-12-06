from django.conf import settings
from django.db import models

from core.models import Audited, BaseModel


class Dismissal(Audited, BaseModel):
    """Someone hid the getting-started guide from their dashboard. Deleting
    the row (the Getting started page's "Show on the dashboard") brings it back."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="guide_dismissal"
    )

    def __str__(self):
        return f"Guide hidden for {self.user}"
