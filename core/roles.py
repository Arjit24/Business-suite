"""Owner, Manager and Staff roles.

Roles are Django groups (created by migration core/0002_roles). Each user has
at most one role, and roles are ranked: a check for Manager also lets Owners
through, and a check for Staff lets everyone with a role through. Superusers
count as Owners. Per-module permissions come from module manifests (step 8).
"""

from enum import IntEnum
from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.db import transaction


class Role(IntEnum):
    """Value is the rank: a higher role passes every check for a lower one."""

    STAFF = 1
    MANAGER = 2
    OWNER = 3

    @property
    def group_name(self) -> str:
        return self.name.capitalize()

    @classmethod
    def from_group_name(cls, name: str) -> "Role | None":
        return cls.__members__.get(name.upper())


ROLE_GROUP_NAMES = [role.group_name for role in Role]

_CACHE_ATTR = "_suite_role"


def get_role(user) -> Role | None:
    """The user's highest role, or None. Cached on the user object per request."""
    if user is None or not user.is_authenticated or not user.is_active:
        return None
    if user.is_superuser:
        return Role.OWNER
    if not hasattr(user, _CACHE_ATTR):
        names = user.groups.filter(name__in=ROLE_GROUP_NAMES).values_list("name", flat=True)
        roles = [Role.from_group_name(n) for n in names]
        setattr(user, _CACHE_ATTR, max(roles, default=None))
    return getattr(user, _CACHE_ATTR)


def with_roles(users) -> list:
    """The users of a queryset, each with its role read in one query for all,
    so get_role() on them costs nothing more (for lists of people)."""
    from django.contrib.auth.models import Group
    from django.db.models import Prefetch

    roles = Prefetch(
        "groups", queryset=Group.objects.filter(name__in=ROLE_GROUP_NAMES), to_attr="_role_groups"
    )
    found = list(users.prefetch_related(roles))
    for user in found:
        names = [Role.from_group_name(group.name) for group in user._role_groups]
        setattr(user, _CACHE_ATTR, max(names, default=None))
    return found


def has_role(user, role: Role) -> bool:
    """True if the user's role is `role` or ranks above it."""
    current = get_role(user)
    return current is not None and current >= role


@transaction.atomic
def assign_role(user, role: Role | None) -> None:
    """Give the user exactly this role (or none), replacing any other role."""
    from django.contrib.auth.models import Group

    from core.audit import record
    from core.models import AuditEntry

    # Read the group directly: get_role() reports superusers as Owner regardless.
    names = user.groups.filter(name__in=ROLE_GROUP_NAMES).values_list("name", flat=True)
    previous = max((Role.from_group_name(n) for n in names), default=None)
    user.groups.remove(*Group.objects.filter(name__in=ROLE_GROUP_NAMES))
    if role is not None:
        user.groups.add(Group.objects.get(name=role.group_name))
    if hasattr(user, _CACHE_ATTR):
        delattr(user, _CACHE_ATTR)
    # Group membership is many-to-many, so model signals don't see it: log it here.
    if previous != role:
        names = [r.group_name if r else None for r in (previous, role)]
        record(AuditEntry.Action.UPDATE, user, changes={"role": names})


def _check(request, role: Role):
    """None if allowed, a login redirect for anonymous users; raises 403 otherwise."""
    if not request.user.is_authenticated:
        return redirect_to_login(request.get_full_path())
    if not has_role(request.user, role):
        raise PermissionDenied
    return None


def role_required(role: Role):
    """View decorator: signed-out users go to login; users without the role get 403."""

    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            return _check(request, role) or view(request, *args, **kwargs)

        return wrapper

    return decorator


class RoleRequiredMixin:
    """Class-based view version of role_required. Set `required_role`."""

    required_role: Role | None = None

    def dispatch(self, request, *args, **kwargs):
        if self.required_role is None:
            raise TypeError(f"{type(self).__name__} must set required_role.")
        return _check(request, self.required_role) or super().dispatch(request, *args, **kwargs)
