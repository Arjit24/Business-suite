"""First-run setup: until there is a named business and an active Owner,
every request is sent to the setup wizard at /setup/.

Once setup is complete the wizard answers 404, so although its URL is on
PUBLIC_URL_NAMES (it has to be reachable before anyone can sign in), it
exposes nothing afterwards.
"""

from django.conf import settings
from django.db.models import Q
from django.shortcuts import redirect

# URL names that stay reachable while setup is incomplete.
ALLOWED_DURING_SETUP = frozenset({"setup", "healthz"})

_complete = False  # cached once true; setup never needs to run twice


def owner_exists() -> bool:
    from core.models import User
    from core.roles import Role

    return (
        User.objects.filter(is_active=True)
        .filter(Q(is_superuser=True) | Q(groups__name=Role.OWNER.group_name))
        .exists()
    )


def profile_exists() -> bool:
    from core.models import BusinessProfile

    return BusinessProfile.objects.exclude(name="").exists()


def is_complete() -> bool:
    global _complete
    if getattr(settings, "SUITE_TEAM", None):
        return True  # a team database always holds a business (core.team.move_in / join)
    if not _complete:
        _complete = profile_exists() and owner_exists()
    return _complete


def forget() -> None:
    """Drop the cached answer (tests, or after restoring a fresh database)."""
    global _complete
    _complete = False


class SetupRequiredMiddleware:
    """Send every request to /setup/ until setup is complete.

    Goes before LoginRequiredMiddleware so a brand-new install shows the
    wizard rather than a sign-in page nobody can use yet.
    Turned off by `SUITE_REQUIRE_SETUP = False` (test settings only).
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        if not getattr(settings, "SUITE_REQUIRE_SETUP", True) or is_complete():
            return None
        if request.resolver_match and request.resolver_match.view_name in ALLOWED_DURING_SETUP:
            return None
        return redirect("setup")
