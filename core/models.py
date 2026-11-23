import uuid

from django.contrib.auth.models import AbstractUser, UserManager
from django.db import models
from django.db.models.functions import Lower


class BaseModel(models.Model):
    """Every suite model inherits this: UUID primary key plus timestamps.

    UUIDs keep IDs unguessable in URLs and make a future sync or merge of two
    installs possible without ID collisions.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class SuiteUserManager(UserManager):
    def get_by_natural_key(self, username):
        # Sign-in ignores case: "Asha" and "asha" are the same account.
        return self.get(**{f"{self.model.USERNAME_FIELD}__iexact": username})


class User(AbstractUser, BaseModel):
    """A person who signs in. Username login; email is optional.

    Counter staff may not have their own email address, so it isn't required.
    """

    REQUIRED_FIELDS = []

    objects = SuiteUserManager()

    class Meta(AbstractUser.Meta):
        swappable = "AUTH_USER_MODEL"
        constraints = [
            models.UniqueConstraint(
                Lower("username"),
                name="core_user_username_ci_unique",
                violation_error_message="A user with that username already exists.",
            ),
        ]

    def __str__(self):
        return self.get_full_name() or self.username
