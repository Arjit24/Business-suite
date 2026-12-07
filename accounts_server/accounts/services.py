"""What the API does, apart from HTTP: making numbers, enrolling devices, issuing tokens and the
Owner actions. Views in ``views.py`` only parse requests and call these."""

import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from . import numbers, signing
from .models import Business, Challenge, Device, FailedAttempt, Member

TOKEN_CONTEXT = "orvel token v1\n"  # noqa: S105 - a signing context, not a secret
REQUEST_CONTEXT = "orvel request v1\n"
MAX_LABEL_BYTES = 1024
PROOF_BYTES = 32
WRAPPED_KEY_BYTES = 12 + 32 + 16  # nonce, the 32-byte label key, the GCM tag
_SCRYPT = {"n": 2**14, "r": 8, "p": 1, "dklen": 32}


class ApiError(Exception):
    def __init__(self, status: int, code: str, detail: str = "", retry_after: int | None = None):
        super().__init__(detail or code)
        self.status, self.code, self.detail = status, code, detail or code
        self.retry_after = retry_after


def revoked() -> ApiError:
    return ApiError(403, "revoked", "This number or device has been revoked.")


def iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="seconds")


# --- Failed tries per number or device ----------------------------------------------------


def _subject_hash(kind: str, value: str) -> str:
    return hmac.new(numbers.pepper(), f"{kind}:{value}".encode(), hashlib.sha256).hexdigest()


def check_not_blocked(subject: str) -> None:
    blocked_until = (
        FailedAttempt.objects.filter(key_hash=subject).values_list("blocked_until", flat=True)
    ).first()
    now = timezone.now()
    if blocked_until and blocked_until > now:
        wait = int((blocked_until - now).total_seconds()) + 1
        raise ApiError(429, "rate_limited", "Too many failed tries; wait and try again.", wait)


def record_failure(subject: str) -> None:
    """Count a failed try; after a few, each further try waits twice as long as the last."""
    with transaction.atomic():
        attempt, _ = FailedAttempt.objects.select_for_update().get_or_create(key_hash=subject)
        attempt.failures += 1
        over = attempt.failures - settings.ACCOUNTS_FAILURES_BEFORE_DELAY
        if over >= 0:
            delay = min(2**over, settings.ACCOUNTS_MAX_DELAY_SECONDS)
            attempt.blocked_until = timezone.now() + timedelta(seconds=delay)
        attempt.save()


# --- Numbers --------------------------------------------------------------------------------


def _new_member_number() -> tuple[str, str]:
    number = numbers.new_number(numbers.MEMBER)
    return number, numbers.number_hash(number)


def find_by_number(model, text: str, kind: str):
    """The active business or member for a typed number, counting wrong tries."""
    try:
        number = numbers.normalise(text, kind)
    except numbers.BadNumber:
        raise ApiError(400, "bad_request", "That isn't a valid number.") from None
    digest = numbers.number_hash(number)
    check_not_blocked(digest)
    found = model.objects.filter(number_hash=digest).first()
    if found is None:
        record_failure(digest)
        raise ApiError(401, "unknown_number", "No account has that number.")
    return found


def _new_business(number_hash: str) -> Business:
    """A business with a fresh business ID (10 digits; a clash is rare, so try again)."""
    for _ in range(10):
        try:
            with transaction.atomic():
                return Business.objects.create(
                    number_hash=number_hash, public_id=numbers.new_business_id()
                )
        except IntegrityError:
            if Business.objects.filter(number_hash=number_hash).exists():
                raise
    raise RuntimeError("Couldn't find a free business ID.")


@transaction.atomic
def create_business(label: bytes | None = None):
    """A new business and its first Owner. Returns (business, number, owner, owner number)."""
    business_number = numbers.new_number(numbers.BUSINESS)
    business = _new_business(numbers.number_hash(business_number))
    owner, owner_number = add_member(business, Member.Role.OWNER, label)
    return business, business_number, owner, owner_number


def add_member(business: Business, role: str, label: bytes | None = None):
    number, digest = _new_member_number()
    member = Member.objects.create(
        business=business, number_hash=digest, number_tail=number[-4:], role=role, label=label
    )
    return member, number


# --- Devices, challenges and tokens ---------------------------------------------------------


def load_device_key(raw: bytes) -> Ed25519PublicKey:
    if len(raw) != 32:
        raise ApiError(400, "bad_request", "A device key is a 32-byte Ed25519 public key.")
    try:
        return Ed25519PublicKey.from_public_bytes(raw)
    except ValueError:
        raise ApiError(400, "bad_request", "Not an Ed25519 public key.") from None


def enrol_device(member_number: str, public_key: bytes) -> tuple[Device, str]:
    load_device_key(public_key)
    member = find_by_number(Member, member_number, numbers.MEMBER)
    if not member.is_active:
        raise revoked()
    try:
        with transaction.atomic():
            device = Device.objects.create(member=member, public_key=public_key)
    except IntegrityError:
        raise ApiError(400, "bad_request", "That device key is already enrolled.") from None
    return device, issue_token(device)


def issue_token(device: Device) -> str:
    member = device.member
    now = timezone.now().replace(microsecond=0)
    key = signing.current_key()
    claims = {
        "business_id": str(member.business_id),
        "member_id": str(member.id),
        "device_id": str(device.id),
        "role": member.role,
        "status": member.status,
        "iat": iso(now),
        "sync_by": iso(now + timedelta(days=settings.ACCOUNTS_SYNC_DAYS)),
        "read_only_after": iso(now + timedelta(days=settings.ACCOUNTS_READ_ONLY_DAYS)),
        "kid": key.kid,
    }
    return signing.sign_token(claims, key)


def _nonce_hash(nonce: str) -> str:
    return hashlib.sha256(nonce.encode()).hexdigest()


def new_challenge() -> tuple[str, datetime]:
    nonce = signing.b64encode(secrets.token_bytes(32))
    expires_at = timezone.now() + timedelta(seconds=settings.ACCOUNTS_CHALLENGE_SECONDS)
    Challenge.objects.create(nonce_hash=_nonce_hash(nonce), expires_at=expires_at)
    if secrets.randbelow(100) == 0:  # now and then, rather than relying only on `prune`
        Challenge.objects.filter(expires_at__lte=timezone.now()).delete()
    return nonce, expires_at


def use_challenge(nonce) -> None:
    """Spend a nonce: each works once, within its five minutes."""
    if not isinstance(nonce, str) or len(nonce) > 100:
        raise ApiError(400, "bad_request", "Missing nonce.")
    used, _ = Challenge.objects.filter(
        nonce_hash=_nonce_hash(nonce), expires_at__gt=timezone.now()
    ).delete()
    if not used:
        raise ApiError(401, "bad_challenge", "That challenge is unknown, used or expired.")


def get_device(device_id) -> Device:
    try:
        return Device.objects.select_related("member__business").get(pk=device_id)
    except (Device.DoesNotExist, ValidationError, ValueError, TypeError):
        raise ApiError(404, "not_found", "No such device.") from None


def check_device_signature(device: Device, nonce: str, message: bytes, signature: bytes) -> None:
    """Spend ``nonce`` and check ``signature`` over ``message`` by ``device``'s key."""
    subject = _subject_hash("device", str(device.id))
    check_not_blocked(subject)
    use_challenge(nonce)
    try:
        Ed25519PublicKey.from_public_bytes(bytes(device.public_key)).verify(signature, message)
    except InvalidSignature:
        record_failure(subject)
        raise ApiError(401, "bad_signature", "The signature doesn't match.") from None


def token_message(device_id: str, nonce: str) -> bytes:
    return f"{TOKEN_CONTEXT}{device_id}\n{nonce}".encode()


def request_message(device_id: str, nonce: str, method: str, path: str, body: bytes) -> bytes:
    digest = hashlib.sha256(body).hexdigest()
    return f"{REQUEST_CONTEXT}{device_id}\n{nonce}\n{method}\n{path}\n{digest}".encode()


def refresh(device_id: str, nonce: str, signature: bytes) -> str:
    device = get_device(device_id)
    check_device_signature(device, nonce, token_message(str(device.id), nonce), signature)
    if not device.is_active:
        raise revoked()
    Device.objects.filter(pk=device.pk).update(last_sync_at=timezone.now())
    return issue_token(device)


# --- Owner actions --------------------------------------------------------------------------


def owner_by_business_number(text: str) -> Business:
    business = find_by_number(Business, text, numbers.BUSINESS)
    if not business.is_active:
        raise revoked()
    return business


# --- The website password (docs/PHASE8_ACCOUNTS.md, step 5b) -------------------------------
#
# The browser (or the app) turns the password into a wrap key, which it keeps, and a 32-byte
# proof, which it sends. The server stores scrypt(HMAC(pepper, proof)) with its own salt, so
# neither the database nor the server ever sees the password, and a stolen database alone
# can't be tested against guesses.


def hash_proof(proof: bytes) -> str:
    salt = secrets.token_bytes(16)
    keyed = hmac.new(numbers.pepper(), proof, hashlib.sha256).digest()
    digest = hashlib.scrypt(keyed, salt=salt, **_SCRYPT)
    return f"scrypt1${signing.b64encode(salt)}${signing.b64encode(digest)}"


def proof_matches(stored: str, proof: bytes) -> bool:
    try:
        scheme, salt, digest = stored.split("$")
        if scheme != "scrypt1":
            return False
        keyed = hmac.new(numbers.pepper(), proof, hashlib.sha256).digest()
        tried = hashlib.scrypt(keyed, salt=signing.b64decode(salt), **_SCRYPT)
        return hmac.compare_digest(tried, signing.b64decode(digest))
    except ValueError:
        return False


def check_website_values(proof, wrapped_key, label) -> None:
    if not isinstance(proof, bytes) or len(proof) != PROOF_BYTES:
        raise ApiError(400, "bad_request", f"proof must be {PROOF_BYTES} bytes.")
    if not isinstance(wrapped_key, bytes) or len(wrapped_key) != WRAPPED_KEY_BYTES:
        raise ApiError(400, "bad_request", f"wrapped_key must be {WRAPPED_KEY_BYTES} bytes.")
    if label is not None and (not isinstance(label, bytes) or len(label) > MAX_LABEL_BYTES):
        raise ApiError(400, "bad_request", "label is too long.")


_KEEP = object()


def set_website_password(
    business: Business, proof: bytes, wrapped_key: bytes, label=_KEEP
) -> Business:
    """Set (or reset) the website password and, when given, the encrypted name (``label``,
    as for members). Earlier
    sign-ins to the Owner pages end (accounts.owner checks ``password_set_at``)."""
    check_website_values(proof, wrapped_key, None if label is _KEEP else label)
    with transaction.atomic():
        business = Business.objects.select_for_update().get(pk=business.pk)
        if not business.is_active:
            raise revoked()
        business.password_hash = hash_proof(proof)
        business.password_set_at = timezone.now()
        business.label_key_wrapped = wrapped_key
        if label is not _KEEP:
            business.label = label
        business.save()
    return business


def owner_by_password(business_id: str, proof: bytes) -> Business:
    """The business for a business ID and website-password proof. Unknown IDs, businesses
    without a password and wrong passwords give the same answer, and count against the ID."""
    try:
        public_id = numbers.normalise_business_id(business_id)
    except numbers.BadNumber:
        raise ApiError(400, "bad_request", "That isn't a business ID.") from None
    subject = _subject_hash("website", public_id)
    check_not_blocked(subject)
    business = Business.objects.filter(public_id=public_id).first()
    stored = business.password_hash if business else ""
    if not stored or not isinstance(proof, bytes) or not proof_matches(stored, proof):
        if not stored:  # spend the same time as a real check
            hashlib.scrypt(bytes(32), salt=bytes(16), **_SCRYPT)
        record_failure(subject)
        raise ApiError(401, "wrong_password", "That business ID and password don't match.")
    if not business.is_active:
        raise revoked()
    return business


def owner_by_device(
    device_id: str, nonce: str, signature: bytes, method: str, path: str, body: bytes
) -> Business:
    device = get_device(device_id)
    message = request_message(str(device.id), nonce, method, path, body)
    check_device_signature(device, nonce, message, signature)
    if not device.is_active:
        raise revoked()
    if device.member.role != Member.Role.OWNER:
        raise ApiError(403, "not_authorised", "Only an Owner can do this.")
    return device.member.business


def member_of(business: Business, member_id) -> Member:
    try:
        return Member.objects.select_related("business").get(pk=member_id, business=business)
    except Member.DoesNotExist:
        raise ApiError(404, "not_found", "No such member.") from None


def _check_last_owner(business: Business, member: Member) -> None:
    others = (
        Member.objects.filter(business=business, role=Member.Role.OWNER)
        .filter(status=Member.Status.ACTIVE)
        .exclude(pk=member.pk)
    )
    if not others.exists():
        raise ApiError(409, "last_owner", "A business needs at least one active Owner.")


def _revoke_devices(member: Member) -> None:
    member.devices.filter(status=Device.Status.ACTIVE).update(
        status=Device.Status.REVOKED, updated_at=timezone.now()
    )


def update_member(business: Business, member_id, changes: dict) -> Member:
    """Change a member's role, label or status (only to revoked)."""
    with transaction.atomic():
        Business.objects.select_for_update().get(pk=business.pk)  # one Owner change at a time
        member = member_of(business, member_id)
        was_active_owner = (
            member.role == Member.Role.OWNER and member.status == Member.Status.ACTIVE
        )
        role = changes.get("role", member.role)
        status = changes.get("status", member.status)
        if was_active_owner and (role != Member.Role.OWNER or status != Member.Status.ACTIVE):
            _check_last_owner(business, member)
        member.role, member.status = role, status
        if "label" in changes:
            member.label = changes["label"]
        member.save()
        if status == Member.Status.REVOKED:
            _revoke_devices(member)
    return member


def reissue(business: Business, member_id) -> tuple[Member, str]:
    """A new number for a member: the old one and all its devices stop working. A revoked
    member becomes active again with the new number."""
    with transaction.atomic():
        Business.objects.select_for_update().get(pk=business.pk)
        member = member_of(business, member_id)
        number, digest = _new_member_number()
        member.number_hash, member.number_tail = digest, number[-4:]
        member.status = Member.Status.ACTIVE
        member.save()
        _revoke_devices(member)
    return member, number


def revoke_device(business: Business, device_id) -> None:
    device = get_device(device_id)
    if device.member.business_id != business.pk:
        raise ApiError(404, "not_found", "No such device.")
    Device.objects.filter(pk=device.pk).update(
        status=Device.Status.REVOKED, updated_at=timezone.now()
    )


def close_business(business: Business) -> Business:
    """Close the account for good: the business, every member and every device answer
    ``revoked`` from now on, and the encrypted labels are deleted. Can't be undone."""
    now = timezone.now()
    with transaction.atomic():
        business = Business.objects.select_for_update().get(pk=business.pk)
        if not business.is_active:
            raise revoked()
        Device.objects.filter(member__business=business, status=Device.Status.ACTIVE).update(
            status=Device.Status.REVOKED, updated_at=now
        )
        business.members.update(status=Member.Status.REVOKED, label=None, updated_at=now)
        business.status = Business.Status.CLOSED
        business.label = business.label_key_wrapped = None
        business.save()
    return business


def prune() -> tuple[int, int]:
    now = timezone.now()
    challenges, _ = Challenge.objects.filter(expires_at__lte=now).delete()
    attempts, _ = FailedAttempt.objects.filter(updated_at__lt=now - timedelta(days=1)).delete()
    return challenges, attempts
