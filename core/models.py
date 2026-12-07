import uuid

from django.contrib.auth.models import AbstractUser, UserManager
from django.db import models
from django.db.models.functions import Lower

from core.validators import (
    validate_country_code,
    validate_currency_code,
    validate_locale,
    validate_timezone,
)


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


class Audited:
    """Mixin: creates, updates and deletes of this model write an AuditEntry.

    Put it first: `class Contact(Audited, BaseModel)`. Signals in core.audit do
    the work. Set `audit_exclude` for fields not worth logging and
    `audit_redact` for fields whose value must never be stored (only the fact
    that they changed is recorded).
    """

    audit_exclude: frozenset[str] = frozenset()
    audit_redact: frozenset[str] = frozenset()


class SuiteUserManager(UserManager):
    def get_by_natural_key(self, username):
        # Sign-in ignores case: "Asha" and "asha" are the same account.
        return self.get(**{f"{self.model.USERNAME_FIELD}__iexact": username})


class User(Audited, AbstractUser, BaseModel):
    """A person who signs in. Username login; email is optional.

    Counter staff may not have their own email address, so it isn't required.
    """

    REQUIRED_FIELDS = []

    # Set when an Owner gives someone a temporary password: they choose their
    # own at the next sign-in (core.accounts.RequirePasswordChangeMiddleware).
    must_change_password = models.BooleanField(default=False)

    # Their Orvel member (Phase 8): the accounts server's id for this
    # person's member number (core.orvel_members). The number itself is never kept.
    orvel_member_id = models.CharField(max_length=64, blank=True, default="", editable=False)

    # Sign-ins have their own audit entries, so last_login updates aren't logged.
    audit_exclude = frozenset({"last_login"})
    audit_redact = frozenset({"password"})

    objects = SuiteUserManager()

    class Meta(AbstractUser.Meta):
        swappable = "AUTH_USER_MODEL"
        constraints = [
            models.UniqueConstraint(
                Lower("username"),
                name="core_user_username_ci_unique",
                violation_error_message="A user with that username already exists.",
            ),
            models.UniqueConstraint(
                fields=["orvel_member_id"],
                condition=~models.Q(orvel_member_id=""),
                name="core_user_orvel_member_unique",
            ),
        ]

    def __str__(self):
        return self.get_full_name() or self.username


class AppendOnlyError(Exception):
    """Raised on any attempt to change or delete an audit entry."""


class AuditEntryQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise AppendOnlyError("Audit entries can't be changed.")

    def delete(self):
        raise AppendOnlyError("Audit entries can't be deleted.")


class AuditEntry(BaseModel):
    """One thing that happened: who did what to which record, and when.

    Append-only: entries can be added but never changed or deleted through
    the ORM or the admin. The actor is stored as an ID plus username snapshot
    (not a foreign key) so deleting a user never rewrites history.
    """

    class Action(models.TextChoices):
        CREATE = "create", "Created"
        UPDATE = "update", "Changed"
        DELETE = "delete", "Deleted"
        LOGIN = "login", "Signed in"
        LOGOUT = "logout", "Signed out"
        LOGIN_FAILED = "login_failed", "Sign-in failed"
        IMPORT = "import", "Imported"
        EXPORT = "export", "Exported"
        BACKUP = "backup", "Backed up"
        RESTORE = "restore", "Restored"

    actor_id = models.UUIDField(null=True, blank=True, db_index=True)
    actor_label = models.CharField(max_length=150, blank=True)
    action = models.CharField(max_length=20, choices=Action.choices)
    object_type = models.CharField(max_length=100, blank=True)  # e.g. "core.user"
    object_id = models.CharField(max_length=64, blank=True)
    object_label = models.CharField(max_length=255, blank=True)
    changes = models.JSONField(default=dict, blank=True)  # {"field": [old, new]}
    ip_address = models.GenericIPAddressField(null=True, blank=True)

    objects = AuditEntryQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["object_type", "object_id"]),
            models.Index(fields=["-created_at"]),
        ]
        verbose_name = "audit entry"
        verbose_name_plural = "audit entries"

    def __str__(self):
        who = self.actor_label or "system"
        what = self.object_label or self.object_type
        return f"{who} {self.get_action_display().lower()} {what}".strip()

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise AppendOnlyError("Audit entries can't be changed.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AppendOnlyError("Audit entries can't be deleted.")


class AddressFields(models.Model):
    """A generic postal address, reusable by any model (business, contacts, …).

    Deliberately loose: postal formats differ by country, so nothing here is
    required and nothing beyond the country code is validated.
    """

    address_line1 = models.CharField("address line 1", max_length=200, blank=True)
    address_line2 = models.CharField("address line 2", max_length=200, blank=True)
    city = models.CharField(max_length=100, blank=True)
    region = models.CharField(
        "state / province / region", max_length=100, blank=True, help_text="If it applies."
    )
    postal_code = models.CharField(max_length=20, blank=True)
    country = models.CharField(
        max_length=2,
        blank=True,
        validators=[validate_country_code],
        help_text="Two-letter ISO 3166 code, like DE or BR.",
    )

    class Meta:
        abstract = True


class BusinessProfile(Audited, AddressFields, BaseModel):
    """The business this install belongs to. There is exactly one row.

    Use `BusinessProfile.get()`; it creates the row on first use. A unique,
    always-true `singleton` column makes a second row impossible at the
    database level, on SQLite and Postgres alike.
    """

    singleton = models.BooleanField(default=True, editable=False, unique=True)

    name = models.CharField("business name", max_length=200)
    legal_name = models.CharField(
        max_length=200, blank=True, help_text="If it differs from the business name."
    )
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=50, blank=True)
    currency = models.CharField(
        max_length=3,
        blank=True,
        validators=[validate_currency_code],
        help_text="Three-letter ISO 4217 code, like EUR or JPY.",
    )
    timezone = models.CharField(max_length=64, default="UTC", validators=[validate_timezone])
    locale = models.CharField(
        max_length=35,
        default="en",
        validators=[validate_locale],
        help_text="Language and region for dates and numbers, like en-GB or pt-BR.",
    )
    require_two_factor = models.BooleanField(
        "require two-step sign-in",
        default=False,
        help_text="Everyone must set up an authenticator app before they can use the suite.",
    )
    # The business's logo (core.logo): a PNG redrawn from the upload, in the
    # suite's file storage. Owners and Managers change it on the profile page.
    logo = models.FileField(upload_to="logo/", blank=True, editable=False)
    # The Orvel account this business belongs to (core.orvel_account); empty
    # when it isn't linked to one (local-only installs).
    orvel_business_id = models.CharField(max_length=64, blank=True, editable=False)

    audit_exclude = frozenset({"singleton"})

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(singleton=True), name="core_businessprofile_single_row"
            ),
        ]

    def __str__(self):
        return self.name or "Business profile"

    @classmethod
    def get(cls) -> "BusinessProfile":
        """The one profile, created empty if it doesn't exist yet."""
        profile, _ = cls.objects.get_or_create(singleton=True)
        return profile

    @classmethod
    def current(cls) -> "BusinessProfile | None":
        """The profile for reading, or None before setup: read once per request
        (core.request_cache) and shared, so never change or save what it returns;
        use get() for that."""
        from core.request_cache import cached

        return cached("business_profile", lambda: cls.objects.first())


class ModuleState(Audited, BaseModel):
    """Whether a module is switched on for this business. Missing row = off.

    Change it through `core.modules.enable()` / `disable()`, which check
    dependencies; saving it directly skips those checks.
    """

    key = models.CharField(max_length=50, unique=True)
    enabled = models.BooleanField(default=False)

    class Meta:
        ordering = ["key"]

    def __str__(self):
        return self.key


class TwoFactor(Audited, BaseModel):
    """Two-step sign-in for one person: the authenticator app's secret.
    `confirmed_at` is empty until they've typed a code from the app."""

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="two_factor")
    secret = models.CharField(max_length=64)  # base32, as authenticator apps expect
    confirmed_at = models.DateTimeField(null=True, blank=True)
    last_step = models.BigIntegerField(default=0)  # the last 30-second step used: no replays

    audit_redact = frozenset({"secret"})
    audit_exclude = frozenset({"last_step"})

    def __str__(self):
        return f"Two-step sign-in for {self.user}"

    @property
    def is_on(self) -> bool:
        return self.confirmed_at is not None


class RecoveryKey(Audited, BaseModel):
    """An Owner's way back in without email: a long one-time key shown once,
    of which only the hash is stored. Using it makes a new one."""

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="recovery_key")
    key_hash = models.CharField(max_length=255)

    audit_redact = frozenset({"key_hash"})

    def __str__(self):
        return f"Recovery key for {self.user}"


class BackupCode(Audited, BaseModel):
    """A one-time code for when the phone is lost. Only its hash is stored."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="backup_codes")
    code_hash = models.CharField(max_length=255)
    used_at = models.DateTimeField(null=True, blank=True)

    audit_redact = frozenset({"code_hash"})

    def __str__(self):
        return f"Backup code for {self.user}"


class JobRun(BaseModel):
    """When a once-a-day job last ran for the business: one row per job.

    Used when the database is shared by several installs (team mode, Postgres),
    so the daily jobs and the automatic backup run once per business rather
    than once per computer; they read and write it under a `core.dblock` lock.
    A single-computer install keeps this state in files instead.
    """

    name = models.CharField(max_length=50, unique=True)
    ran_at = models.DateTimeField()
    done = models.JSONField(default=list, blank=True)

    def __str__(self):
        return f"{self.name} at {self.ran_at:%Y-%m-%d %H:%M}"

    @classmethod
    def last(cls, name):
        """When `name` last ran, or None."""
        return cls.objects.filter(name=name).values_list("ran_at", flat=True).first()

    @classmethod
    def record(cls, name, done=()):
        from django.utils import timezone

        cls.objects.update_or_create(
            name=name, defaults={"ran_at": timezone.now(), "done": list(done)}
        )


class TeamInvite(Audited, BaseModel):
    """A one-time code that lets another computer join the team (team mode).

    Only a hash of the code is kept: the code itself is shown once to the
    Owner who made it. A new install uses it through the gate login and
    `orvel_gate.use_invite` (core.team_invites), which marks it used, once.
    """

    audit_redact = frozenset({"code_hash"})

    code_hash = models.CharField(max_length=64, unique=True)  # sha256 of the secret part
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)
    used_on = models.CharField(max_length=100, blank=True)  # the joining computer's name
    created_by_id = models.UUIDField(null=True, blank=True)
    created_by_label = models.CharField(max_length=150, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Team invite by {self.created_by_label or 'system'}"


class UserKey(Audited, BaseModel):
    """A person's key pair, for data sealed to them (core.user_keys).

    The public half is readable by everyone (anyone may seal something to a
    person); the private half is kept only locked, in `KeyWrap`s under the
    person's password (and an Owner's recovery key). Each person has one
    current key. A key whose password nobody knows any more (after a reset)
    is retired, not deleted: what was sealed to it stays openable with the old
    password or the recovery key until someone re-seals it to the new key.
    """

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="keys")
    public_key = models.CharField(max_length=64)  # X25519, base64
    retired_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["user", "-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["user"],
                condition=models.Q(retired_at__isnull=True),
                name="core_userkey_one_current",
            )
        ]

    def __str__(self):
        return f"Key of {self.user}" + (" (retired)" if self.retired_at else "")


class KeyWrap(Audited, BaseModel):
    """A UserKey's private half, encrypted (AES-GCM) under a key derived
    (Argon2id, its own salt) from the person's password or recovery key."""

    class Kind(models.TextChoices):
        PASSWORD = "password", "Password"
        RECOVERY = "recovery", "Recovery key"

    audit_redact = frozenset({"data", "kdf"})

    key = models.ForeignKey(UserKey, on_delete=models.CASCADE, related_name="wraps")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    kdf = models.JSONField(default=dict)  # salt and Argon2id settings
    data = models.TextField()  # nonce + ciphertext, base64

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["key", "kind"], name="core_keywrap_one_per_kind")
        ]

    def __str__(self):
        return f"{self.get_kind_display()} lock of {self.key}"


class SharedSetting(Audited, BaseModel):
    """Settings every install of a team uses (team mode): one row per kind,
    "email" (core.mailer) and "cloud_backup" (core.cloud_backup).

    A single-computer install keeps these in files in the data folder instead;
    core.shared_settings chooses. `secret` (the mail password, storage keys)
    is readable by Owners' logins only, and the whole "cloud_backup" row too
    (core/db_access.py). `status` is what the app notes as it works (the last
    cloud backup), not a setting, so it isn't in the audit log.
    """

    audit_redact = frozenset({"secret"})
    audit_exclude = frozenset({"status"})

    name = models.CharField(max_length=50, unique=True)
    value = models.JSONField(default=dict, blank=True)
    secret = models.JSONField(default=dict, blank=True)
    status = models.JSONField(default=dict, blank=True)

    def __str__(self):
        return f"{self.name} settings"


class OutgoingEmail(BaseModel):
    """An email waiting to be sent by an Owner's computer (team mode).

    In team mode only Owners' logins can read the mail password, so an email
    asked for by anyone else (an invoice emailed by Staff, a Manager's
    computer running the daily reminders) waits here until an install where
    an Owner is signed in sends it (core.mailer.send_waiting). Sent emails
    are deleted; the audit log keeps the record of both steps.
    """

    to = models.JSONField(default=list)
    subject = models.CharField(max_length=200)
    body = models.TextField()
    attachments = models.JSONField(default=list, blank=True)  # [name, base64, mime]
    about_type = models.CharField(max_length=100, blank=True)
    about_id = models.CharField(max_length=64, blank=True)
    about_label = models.CharField(max_length=200, blank=True)
    asked_by_id = models.UUIDField(null=True, blank=True)
    asked_by_label = models.CharField(max_length=150, blank=True)
    tries = models.PositiveSmallIntegerField(default=0)
    error = models.TextField(blank=True)

    class Meta:
        ordering = ["created_at"]

    def __str__(self):
        return f"Email to {', '.join(self.to)}: {self.subject}"
