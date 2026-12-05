"""What the accounts server stores: random ids, hashed numbers, roles, device public keys and
encrypted labels. No names, emails, phone numbers, business names or IP addresses."""

import uuid

from django.db import models


class BaseModel(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class Business(BaseModel):
    class Status(models.TextChoices):
        ACTIVE = "active"
        CLOSED = "closed"

    number_hash = models.CharField(max_length=64, unique=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)
    plan = models.CharField(max_length=20, default="free")  # for billing later

    def __str__(self):
        return f"business {self.id}"

    @property
    def is_active(self):
        return self.status == self.Status.ACTIVE


class Member(BaseModel):
    class Role(models.TextChoices):
        OWNER = "owner"
        MANAGER = "manager"
        STAFF = "staff"

    class Status(models.TextChoices):
        ACTIVE = "active"
        REVOKED = "revoked"

    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name="members")
    number_hash = models.CharField(max_length=64, unique=True)
    # The last four characters of the number, so Owner pages can tell numbers apart when there
    # is no label. The other 75 random bits stay secret.
    number_tail = models.CharField(max_length=4)
    role = models.CharField(max_length=10, choices=Role.choices)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)
    # Encrypted in the app with a key from the business number; opaque bytes here.
    label = models.BinaryField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["business", "status", "role"])]

    def __str__(self):
        return f"member {self.id}"

    @property
    def is_active(self):
        return self.status == self.Status.ACTIVE and self.business.is_active


class Device(BaseModel):
    class Status(models.TextChoices):
        ACTIVE = "active"
        REVOKED = "revoked"

    member = models.ForeignKey(Member, on_delete=models.CASCADE, related_name="devices")
    public_key = models.BinaryField(unique=True)  # raw Ed25519, 32 bytes
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)
    last_sync_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"device {self.id}"

    @property
    def is_active(self):
        return self.status == self.Status.ACTIVE and self.member.is_active


class Challenge(BaseModel):
    """A one-time nonce for a device to sign; deleted when used or after it expires."""

    nonce_hash = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField(db_index=True)

    def __str__(self):
        return f"challenge {self.id}"


class FailedAttempt(BaseModel):
    """Failed tries against one number or device, keyed by a hash of what was tried, so
    guessing at one target slows down. No address or other detail of who tried."""

    key_hash = models.CharField(max_length=64, unique=True)
    failures = models.PositiveIntegerField(default=0)
    blocked_until = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"failed attempts {self.id}"
