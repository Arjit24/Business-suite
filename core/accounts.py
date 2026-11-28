"""Accounts: adding people, passwords, and the ways back in.

Three ways to get back into an account:

- Email: "Forgot your password?" sends a one-time link, when email is set
  up in Settings → Email and the person has an address. The link uses
  Django's password-reset tokens, so it stops working once the password
  changes, and after PASSWORD_RESET_TIMEOUT.
- An Owner resets anyone's password on the Users page: a temporary password
  shown once, which the person must change at their next sign-in.
- An Owner who is locked out uses their recovery key (shown once at setup,
  or made on the Security page). It works offline; tries are limited.

Passwords and keys are never written to the audit log; the fact that one
changed, and who changed it, is.
"""

import secrets

from django.contrib.auth import password_validation
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.tokens import default_token_generator
from django.core.cache import cache
from django.db import transaction
from django.db.models import Q
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from core import audit, mailer
from core.models import AuditEntry, BusinessProfile, RecoveryKey, User
from core.roles import Role, assign_role, get_role, has_role

# Letters and digits that can't be mistaken for each other when read aloud or copied.
ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
RECOVERY_TRIES = 5  # per username and address, per 15 minutes
RECOVERY_WINDOW = 15 * 60


class AccountError(ValueError):
    """Something can't be done; the message says why, in plain words."""


def _random(groups: int, size: int = 4) -> str:
    return "-".join("".join(secrets.choice(ALPHABET) for _ in range(size)) for _ in range(groups))


def temporary_password() -> str:
    """Easy to read out or type: 'K7QP-3MZX-W9TA' (about 60 bits)."""
    return _random(3)


def _log(user, what: str, *, by=None) -> None:
    audit.record(AuditEntry.Action.UPDATE, user, changes={"password": [None, what]}, user=by)


# --- people ---------------------------------------------------------------------------


def owners() -> list:
    return [u for u in User.objects.filter(is_active=True) if get_role(u) == Role.OWNER]


def is_last_owner(user) -> bool:
    return get_role(user) == Role.OWNER and len(owners()) <= 1


@transaction.atomic
def add_user(*, username, role, first_name="", last_name="", email="", by=None):
    """A new account with a temporary password. Returns (user, password)."""
    username = username.strip()
    if User.objects.filter(username__iexact=username).exists():
        raise AccountError("Someone already has that username.")
    password = temporary_password()
    user = User.objects.create_user(
        username, email=email.strip(), password=password, first_name=first_name, last_name=last_name
    )
    user.must_change_password = True
    user.save(update_fields=["must_change_password"])
    assign_role(user, role)
    return user, password


@transaction.atomic
def update_user(user, *, role, is_active, first_name, last_name, email, by=None):
    """Change someone's details. Refuses to remove the last active Owner."""
    if by is not None and user.pk == by.pk and not is_active:
        raise AccountError("You can't switch off your own account.")
    losing_owner = get_role(user) == Role.OWNER and (role != Role.OWNER or not is_active)
    if losing_owner and is_last_owner(user):
        raise AccountError("This is the only Owner. Make someone else an Owner first.")
    user.first_name, user.last_name, user.email = first_name, last_name, email.strip()
    user.is_active = is_active
    user.save()
    if not user.is_superuser:
        assign_role(user, role)
    return user


# --- passwords ------------------------------------------------------------------------


def set_password(user, raw: str, *, must_change=False, by=None, what="changed") -> None:
    """Check it against the password rules, then save it. ValidationError if weak."""
    password_validation.validate_password(raw, user)
    user.set_password(raw)
    user.must_change_password = must_change
    user.save(update_fields=["password", "must_change_password"])
    _log(user, what, by=by)


def reset_to_temporary(user, *, by) -> str:
    """An Owner gives someone a temporary password. Returns it, to show once."""
    password = temporary_password()
    user.set_password(password)
    user.must_change_password = True
    user.save(update_fields=["password", "must_change_password"])
    _log(user, f"reset by {by.get_username()}", by=by)
    return password


def email_ready() -> bool:
    return mailer.is_set_up()


def reset_link(request, user) -> str:
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = default_token_generator.make_token(user)
    return request.build_absolute_uri(reverse("password_reset_confirm", args=[uid, token]))


def email_reset_link(request, user, *, by=None) -> None:
    """Send the person a link to choose a new password. MailError if it can't."""
    if not user.email:
        raise AccountError(f"{user.get_username()} has no email address.")
    business = BusinessProfile.get().name or "Business Suite"
    mailer.send(
        to=[user.email],
        subject=f"Choose a new password for {business}",
        body=(
            f"Hello {user.get_short_name() or user.get_username()},\n\n"
            f"Someone asked to reset the password for your account ({user.get_username()}) "
            f"at {business}. To choose a new one, open this link:\n\n"
            f"{reset_link(request, user)}\n\n"
            "The link works once and runs out after a few days. If you didn't ask for this, "
            "you can ignore this email: your password stays as it is.\n"
        ),
        about=user,
        user=by,
    )


def forgot_password(request, identifier: str) -> int:
    """Email reset links to the active accounts with this username or email
    address. Returns how many were sent; the page never says, so nobody can
    find out which usernames or addresses exist."""
    identifier = identifier.strip()
    if not identifier or not email_ready():
        return 0
    sent = 0
    for user in User.objects.filter(
        Q(username__iexact=identifier) | Q(email__iexact=identifier), is_active=True
    ).exclude(email=""):
        try:
            email_reset_link(request, user)
            sent += 1
        except (mailer.MailError, AccountError):
            continue
    return sent


# --- recovery keys --------------------------------------------------------------------


def new_recovery_key(user) -> str:
    """Make (or replace) an Owner's recovery key. Returns it once, in plain text."""
    if not has_role(user, Role.OWNER):
        raise AccountError("Only Owners have a recovery key.")
    key = _random(5)  # about 100 bits
    RecoveryKey.objects.update_or_create(user=user, defaults={"key_hash": make_password(key)})
    return key


def has_recovery_key(user) -> bool:
    return RecoveryKey.objects.filter(user=user).exists()


def _tries_key(username: str, address: str) -> str:
    return f"recovery-tries:{username.lower()}:{address}"


def recover(request, username: str, key: str, new_password: str) -> str:
    """Reset an Owner's password with their recovery key. Returns their new
    recovery key (the old one is used up). AccountError if it doesn't match;
    ValidationError if the new password is too weak."""
    address = request.META.get("REMOTE_ADDR", "")
    tries = _tries_key(username, address)
    if cache.get(tries, 0) >= RECOVERY_TRIES:
        raise AccountError("Too many tries. Wait 15 minutes and try again.")
    user = User.objects.filter(username__iexact=username.strip(), is_active=True).first()
    found = RecoveryKey.objects.filter(user=user).first() if user else None
    typed = key.strip().upper().replace(" ", "")
    if not (found and has_role(user, Role.OWNER) and check_password(typed, found.key_hash)):
        cache.add(tries, 0, RECOVERY_WINDOW)
        cache.incr(tries)
        audit.record(
            AuditEntry.Action.LOGIN_FAILED,
            object_type="core.user",
            object_label=username[:150],
            changes={"recovery_key": [None, "didn't match"]},
        )
        raise AccountError("That username and recovery key don't match.")
    password_validation.validate_password(new_password, user)
    with transaction.atomic():
        set_password(user, new_password, what="reset with the recovery key", by=user)
        fresh = new_recovery_key(user)
    cache.delete(tries)
    return fresh


# --- making people change a temporary password ------------------------------------------


class RequirePasswordChangeMiddleware:
    """Someone signed in with a temporary password can only choose a new one
    (or sign out) until they have."""

    ALLOWED = {"password_change", "logout", "healthz"}

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated or not user.must_change_password:
            return None
        name = request.resolver_match.url_name if request.resolver_match else None
        if name in self.ALLOWED or request.path.startswith(("/static/", "/media/")):
            return None
        return redirect("password_change")
