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

Team mode (core.team_login): each person also has their own database login,
whose password comes from their Orvel password. Everything here keeps it in
step: adding someone creates it, a password change or reset changes it, and
switching someone off stops it signing in and ends its connections. A person
changes their own on their own connection; everything else needs the Owner's
admin connection, unlocked only while an Owner who keeps it on this computer
is signed in here (`NEEDS_ADMIN` otherwise). Emailed reset links don't work in
team mode (the page they open has no way into the database); the Owner resets
passwords instead, and an Owner's recovery key opens the admin connection kept
on their computer.

Each person's own key pair (core.user_keys, which opens People's HR data)
follows their password the same way: locked again under a new password when
it's open, otherwise retired (never deleted) and a new one made, with the
"keys.sync" hook letting whoever is signed in re-seal data to the new one.

Orvel member numbers (Phase 8, core.orvel_members): when the business is
linked to an Orvel account, adding someone asks the accounts server for their
member number (shown once, with the temporary password), and changing a
role, switching someone off or giving them a new number goes to the server
first; the local account changes only once it agreed, so offline nothing
changes. An Owner's app applies the server's revocations and role changes
here at each sync (`sync_orvel_members`), including team mode's database logins.
"""

import contextlib
import logging
import secrets

from django.contrib.auth import password_validation
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.tokens import default_token_generator
from django.core.cache import cache
from django.db import connection, transaction
from django.db.models import Q
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from core import (
    audit,
    db_grants,
    mailer,
    orvel_account,
    orvel_members,
    team,
    team_admin,
    team_login,
    team_roles,
    user_keys,
)
from core.models import AuditEntry, BusinessProfile, RecoveryKey, User
from core.roles import Role, assign_role, get_role, has_role

# Letters and digits that can't be mistaken for each other when read aloud or copied.
ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
RECOVERY_TRIES = 5  # per username and address, per 15 minutes
RECOVERY_WINDOW = 15 * 60


log = logging.getLogger(__name__)

NEEDS_ADMIN = (
    "Your team's database needs its admin login for this. Sign in as an Owner on the computer "
    "where team mode was set up, or keep the admin login on this one (Settings → Team mode)."
)


class AccountError(ValueError):
    """Something can't be done; the message says why, in plain words."""


class OrvelRefused(AccountError):
    """The accounts server refused, or couldn't be reached: nothing changed."""


@contextlib.contextmanager
def _orvel():
    """Orvel's errors as AccountError, saying that nothing changed."""
    try:
        yield
    except orvel_account.Offline as error:
        raise OrvelRefused(f"{error} Nothing was changed.") from error
    except orvel_account.AccountError as error:
        raise OrvelRefused(str(error)) from error


def _linked(user) -> bool:
    """`user` has an Orvel member number the server knows (accounts on)."""
    return bool(user.orvel_member_id) and orvel_members.is_on()


def _admin(admin=None):
    """The team database's admin connection, unlocked on this computer.
    AccountError when it isn't."""
    if admin is not None:
        return admin
    login = team_login.current()
    if login is None or login.admin is None:
        raise AccountError(NEEDS_ADMIN)
    return login.admin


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


def add_user(*, username, role, first_name="", last_name="", email="", by=None):
    """A new account with a temporary password. Returns (user, password).

    When the business has an Orvel account, the server makes their member
    number first (`by` must be an Owner it accepts); it's on the returned
    user as `member_number`, to show once."""
    username = username.strip()
    admin = _admin() if team.is_on() else None
    if User.objects.filter(username__iexact=username).exists():
        raise AccountError("Someone already has that username.")
    member_id = number = ""
    if orvel_members.is_on():
        label_for = User(username=username, first_name=first_name, last_name=last_name)
        with _orvel():
            member_id, number = orvel_members.add_member(by, role, label_for)
    try:
        user, password = _add_here(
            username, role, first_name, last_name, email, admin, member_id=member_id
        )
    except Exception:
        if member_id:  # not added here: the number mustn't stay usable
            with contextlib.suppress(orvel_account.AccountError):
                orvel_members.change(by, member_id, revoke=True)
        raise
    user.member_number = number
    return user, password


@transaction.atomic
def _add_here(username, role, first_name, last_name, email, admin, *, member_id=""):
    password = temporary_password()
    user = User.objects.create_user(
        username, email=email.strip(), password=password, first_name=first_name, last_name=last_name
    )
    user.must_change_password = True
    user.orvel_member_id = member_id
    user.save(update_fields=["must_change_password", "orvel_member_id"])
    assign_role(user, role)
    user_keys.password_changed(user, password)  # their key pair, under the temporary password
    if admin is not None:  # last: if it fails, the new account is rolled back
        team_roles.put_login(admin, username=username, user_pk=user.pk, password=password)
        db_grants.sync_person(admin, user)
    user_keys.sync(user)  # e.g. a new Manager gets People's HR key from the Owner
    return user, password


def update_user(user, *, role, is_active, first_name, last_name, email, by=None):
    """Change someone's details. Refuses to remove the last active Owner.

    With an Orvel member number, a new role or switching them off goes to
    the accounts server first (refused offline); switching them back on
    needs a new number (`give_member_number`)."""
    if by is not None and user.pk == by.pk and not is_active:
        raise AccountError("You can't switch off your own account.")
    losing_owner = get_role(user) == Role.OWNER and (role != Role.OWNER or not is_active)
    if losing_owner and is_last_owner(user):
        raise AccountError("This is the only Owner. Make someone else an Owner first.")
    switching = user.is_active != is_active
    regrouping = not user.is_superuser and get_role(user) != role
    admin = _admin() if team.is_on() and (switching or regrouping) else None
    if _linked(user):
        if switching and is_active:
            raise AccountError(
                f"{user.get_username()}'s Orvel member number is switched off. Give them a new "
                "one (below) to switch them back on."
            )
        renamed = (user.first_name, user.last_name) != (first_name, last_name)
        if regrouping or (switching and not is_active):
            named = User(username=user.username, first_name=first_name, last_name=last_name)
            with _orvel():
                orvel_members.change(
                    by,
                    user.orvel_member_id,
                    role=role if regrouping else None,
                    revoke=switching and not is_active,
                    user=named,
                )
        elif renamed and orvel_members.held_number(getattr(by, "pk", None)):
            named = User(username=user.username, first_name=first_name, last_name=last_name)
            try:  # only the label: never worth refusing a new name for
                orvel_members.change(by, user.orvel_member_id, user=named)
            except orvel_account.AccountError as error:
                log.info("Couldn't update the Orvel label of %s: %s", user.pk, error)
    return _update_here(user, role, is_active, first_name, last_name, email, admin)


@transaction.atomic
def _update_here(user, role, is_active, first_name, last_name, email, admin):
    switching = user.is_active != is_active
    regrouping = not user.is_superuser and get_role(user) != role
    user.first_name, user.last_name, user.email = first_name, last_name, email.strip()
    user.is_active = is_active
    user.save()
    if not user.is_superuser:
        assign_role(user, role)
    if admin is not None and regrouping:
        db_grants.sync_person(admin, user)  # the database follows the new role
    if admin is not None and switching:
        if is_active:
            team_roles.switch_on(admin, user.pk)
        else:
            _end_database_login(admin, user)
    if team.is_on() and role != Role.OWNER:
        team_admin.remove(user.get_username())  # can't unlock the admin login any more
    if role != Role.OWNER or not is_active:
        orvel_members.forget(user)  # no business number kept for them here
    if not is_active:
        user_keys.forget_user(user.pk)
        orvel_account.forget_device(user.pk)
    user_keys.sync(user)  # sealed data follows the new role
    return user


def _end_database_login(admin, user) -> int:
    """Team mode: no more sign-ins as this person, their open connections
    ended, and signed out on this computer. Returns how many connections
    were ended (other computers' sessions end at their next page)."""
    ended = team_roles.switch_off(admin, user.pk)
    team_login.forget_user(user.pk)
    return ended


def switch_off(user, *, by=None) -> int:
    """Switch someone off in one click: they can't sign in any more, and in
    team mode their database login is disabled at once and its open
    connections ended. Returns how many connections were ended. Their
    Orvel member number is switched off first, on the server."""
    if not user.is_active:
        return 0
    if by is not None and user.pk == by.pk:
        raise AccountError("You can't switch off your own account.")
    if is_last_owner(user):
        raise AccountError("This is the only Owner. Make someone else an Owner first.")
    admin = _admin() if team.is_on() else None
    if _linked(user):
        with _orvel():
            orvel_members.change(by, user.orvel_member_id, revoke=True)
    return _switch_off_here(user, admin)


@transaction.atomic
def _switch_off_here(user, admin) -> int:
    user.is_active = False
    user.save()  # audited
    user_keys.forget_user(user.pk)
    user_keys.sync(user)
    orvel_members.forget(user)
    orvel_account.forget_device(user.pk)
    if admin is None:
        return 0
    team_admin.remove(user.get_username())
    return _end_database_login(admin, user)


# --- Orvel member numbers ----------------------------------------------------------------


def give_member_number(user, *, by) -> str:
    """A new Orvel member number for `user`, to show once: reissued (the old
    one and their computers stop working) or, if they have none yet, made.
    Someone switched off is switched back on, as the server makes the member
    active again. Returns the number."""
    if not orvel_members.is_on():
        raise AccountError("This business isn't linked to an Orvel account.")
    switching_on = not user.is_active
    admin = _admin() if team.is_on() and switching_on else None
    member_id = user.orvel_member_id
    with _orvel():
        if member_id:
            number = orvel_members.reissue(by, member_id)
        else:
            role = get_role(user) or Role.STAFF
            member_id, number = orvel_members.add_member(by, role, user)
    with transaction.atomic():
        user.orvel_member_id = member_id
        user.is_active = True
        user.save()  # audited
        audit.record(
            AuditEntry.Action.UPDATE,
            user,
            changes={"orvel_member_number": [None, "new number"]},
            user=by,
        )
    orvel_account.forget_device(user.pk)  # they enter the new number on each computer
    if admin is not None:
        team_roles.switch_on(admin, user.pk)
    return number


def sync_orvel_members(owner_id) -> list[str]:
    """An Owner's app (the desktop loop, after their own token is refreshed):
    fetch the business's members and apply revocations and role changes made
    elsewhere (the website, another Owner) to the people here. In team mode
    this needs the Owner's admin login, held while they're signed in here,
    to switch database logins off and regroup them. Returns what it did."""
    login = None
    if team.is_on():
        login = next(
            (
                found
                for found in team_login.signed_in(Role.OWNER)
                if found.user_id == str(owner_id) and found.admin is not None
            ),
            None,
        )
        if login is None:
            return ["members not synced: no admin login held here"]
    with team_login.as_login(login) if login else contextlib.nullcontext():
        owner = User.objects.filter(pk=owner_id, is_active=True).first()
        if owner is None:
            return []
        try:
            found = orvel_members.members(owner)
        except orvel_account.AccountError as error:
            return [f"members not synced: {error}"]
        return apply_orvel_members(found, admin=login.admin if login else None)


def apply_orvel_members(found, *, admin=None) -> list[str]:
    """Make the people here match the server's `found` members: a revoked
    number switches its person off (team mode: database login NOLOGIN), a
    new role is assigned (team mode: the login's groups follow). Never the
    last active Owner (the server keeps that rule too)."""
    by_id = {m.get("id"): m for m in found if isinstance(m, dict)}
    done = []
    people = User.objects.filter(is_active=True).exclude(orvel_member_id="")
    for user in people.order_by("username"):
        member = by_id.get(user.orvel_member_id)
        if member is None:
            continue
        if member.get("status") == "revoked":
            if is_last_owner(user):
                log.warning("Orvel revoked the last Owner %s; kept active here", user.pk)
                continue
            _switch_off_here(user, admin)
            done.append(f"{user.get_username()} switched off (number revoked)")
            continue
        role = orvel_members.ROLES.get(member.get("role"))
        current = get_role(user)
        if role is None or role == current or user.is_superuser:
            continue
        if current == Role.OWNER and is_last_owner(user):
            log.warning("Orvel says the last Owner %s isn't one; kept here", user.pk)
            continue
        with transaction.atomic():
            assign_role(user, role)
            audit.record(
                AuditEntry.Action.UPDATE,
                user,
                changes={"role": [current.name.title() if current else None, role.name.title()]},
            )
        if admin is not None:
            db_grants.sync_person(admin, user)
        if role != Role.OWNER:
            if team.is_on():
                team_admin.remove(user.get_username())
            orvel_members.forget(user)
        user_keys.sync(user)
        done.append(f"{user.get_username()} is now {role.name.title()}")
    return done


# --- passwords ------------------------------------------------------------------------


def _own(user) -> team_login.Login | None:
    """The Login of this request, if it is `user`'s own."""
    login = team_login.current()
    return login if login is not None and login.user_id == str(user.pk) else None


def set_password(
    user, raw: str, *, must_change=False, by=None, what="changed", admin=None, private=None
) -> bytes:
    """Check it against the password rules, then save it. ValidationError if weak.

    In team mode the person's database login changes too, in the same
    transaction when it's their own (on their own connection), otherwise
    through the admin connection (AccountError without one).

    Their key pair is locked under the new password when it's open (`private`
    or held for them in this request), otherwise renewed (core.user_keys).
    Returns their current private key."""
    password_validation.validate_password(raw, user)
    own = _own(user) if team.is_on() and admin is None else None
    if team.is_on() and own is None:
        admin = _admin(admin)
    with transaction.atomic():
        user.set_password(raw)
        user.must_change_password = must_change
        user.save(update_fields=["password", "must_change_password"])
        _log(user, what, by=by)
        private, renewed = user_keys.password_changed(user, raw, private=private)
        orvel_account.password_changed(user, raw)  # the device key on this computer
        orvel_members.password_changed(user, raw)  # an Owner's business number here
        secret = None
        if own is not None:
            with connection.cursor() as cursor:
                secret = team_roles.change_own_password(cursor, raw)
        elif admin is not None:
            team_roles.put_login(admin, username=user.get_username(), user_pk=user.pk, password=raw)
    if secret is not None:
        own.secret = secret  # new connections use the new password
        if own.admin is not None:
            team_admin.wrap(own.admin, raw, username=user.get_username())
    elif admin is not None:
        team_login.forget_user(user.pk)
        if get_role(user) == Role.OWNER and admin is not None:
            team_admin.wrap(admin, raw, username=user.get_username())
    if renewed:
        user_keys.sync(user)
    return private


def reset_to_temporary(user, *, by) -> str:
    """An Owner gives someone a temporary password. Returns it, to show once."""
    admin = _admin() if team.is_on() else None
    password = temporary_password()
    with transaction.atomic():
        user.set_password(password)
        user.must_change_password = True
        user.save(update_fields=["password", "must_change_password"])
        _log(user, f"reset by {by.get_username()}", by=by)
        # Their old key can't be opened now: retired, kept for what's sealed to it.
        user_keys.password_changed(user, password)
        orvel_account.password_changed(user, password)  # can't be opened now: forgotten
        orvel_members.forget(user)  # nor can their copy of the business number
        if admin is not None:
            team_roles.put_login(
                admin, username=user.get_username(), user_pk=user.pk, password=password
            )
    if admin is not None:
        team_login.forget_user(user.pk)  # signed out on this computer
        team_admin.remove(user.get_username(), team_admin.PASSWORD)  # can't be opened now
    user_keys.sync(user)  # whoever resets re-seals what they can to the new key
    return password


def email_ready() -> bool:
    """Can reset links be emailed? Never in team mode (see the top of this module)."""
    return not team.is_on() and mailer.is_set_up()


def reset_link(request, user) -> str:
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = default_token_generator.make_token(user)
    return request.build_absolute_uri(reverse("password_reset_confirm", args=[uid, token]))


def email_reset_link(request, user, *, by=None) -> None:
    """Send the person a link to choose a new password. MailError if it can't."""
    if team.is_on():
        raise AccountError("In team mode, reset the password here and give it to them instead.")
    if not user.email:
        raise AccountError(f"{user.get_username()} has no email address.")
    business = BusinessProfile.get().name or "Orvel"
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


def new_recovery_key(user, *, admin=None, private=None) -> str:
    """Make (or replace) an Owner's recovery key. Returns it once, in plain text.

    In team mode, when the admin connection is unlocked here, a copy of it is
    kept under the new key, so the key can reset the Owner's password on this
    computer later. Likewise their key pair (core.user_keys), when it's open
    (`private`, or held for them in this request)."""
    if not has_role(user, Role.OWNER):
        raise AccountError("Only Owners have a recovery key.")
    key = _random(5)  # about 100 bits
    RecoveryKey.objects.update_or_create(user=user, defaults={"key_hash": make_password(key)})
    user_keys.lock_with_recovery(user, key, private=private)
    if team.is_on():
        if admin is None:
            login = _own(user)
            admin = login.admin if login is not None else None
        if admin is not None:
            team_admin.wrap(admin, key, username=user.get_username(), kind=team_admin.RECOVERY)
        else:
            team_admin.remove(user.get_username(), team_admin.RECOVERY)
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
    typed = key.strip().upper().replace(" ", "")
    admin = None
    if team.is_on():
        # The key opens the admin connection kept on this computer, which is
        # the only way into the database for someone who isn't signed in.
        admin = team_admin.unwrap(typed, username=username, kind=team_admin.RECOVERY)
        if admin is None:
            _recovery_failed(tries, username, record=False)
    with team_login.acting_as(admin.user, admin.password) if admin else contextlib.nullcontext():
        user = User.objects.filter(username__iexact=username.strip(), is_active=True).first()
        found = RecoveryKey.objects.filter(user=user).first() if user else None
        if not (found and has_role(user, Role.OWNER) and check_password(typed, found.key_hash)):
            _recovery_failed(tries, username)
        password_validation.validate_password(new_password, user)
        # The key also opens their key pairs: the current one is kept (locked
        # under the new password); retired ones are re-sealed from (`sync`).
        opened = user_keys.open_with_recovery(user, typed)
        key = user_keys.current_key(user)
        with transaction.atomic():
            private = set_password(
                user,
                new_password,
                what="reset with the recovery key",
                by=user,
                admin=admin,
                private=opened.get(str(key.pk)) if key else None,
            )
            fresh = new_recovery_key(user, admin=admin, private=private)
        current = user_keys.current_key(user)
        opened[str(current.pk)] = private
        user_keys.sync(user, user_keys.Held(str(user.pk), opened))
    cache.delete(tries)
    return fresh


def _recovery_failed(tries: str, username: str, *, record=True):
    cache.add(tries, 0, RECOVERY_WINDOW)
    cache.incr(tries)
    if record:  # in team mode with no way into the database, the count is all there is
        audit.record(
            AuditEntry.Action.LOGIN_FAILED,
            object_type="core.user",
            object_label=username[:150],
            changes={"recovery_key": [None, "didn't match"]},
        )
    raise AccountError("That username and recovery key don't match.")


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
