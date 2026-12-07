from types import SimpleNamespace

from django.conf import settings
from django.utils.functional import SimpleLazyObject

from core import logo
from core.models import BusinessProfile
from core.modules import menu_for
from core.roles import Role, has_role
from suite import __version__ as SUITE_VERSION


def asset_version() -> str:
    """Changes whenever the suite's own stylesheet changes, so browsers and the
    desktop window fetch the new one after an update instead of a cached copy."""
    try:
        files = ("static/suite/suite.css", "static/suite/suite.js")
        return str(max(int((settings.BASE_DIR / name).stat().st_mtime) for name in files))
    except OSError:
        return "0"


def mark_active(groups, path):
    """Mark the menu entry whose URL is the longest prefix of `path`, and its group."""
    best, best_len = None, -1
    for group in groups:
        for entry in [*group["children"], group]:  # a page wins over its group on a tie
            if path.startswith(entry["url"]) and len(entry["url"]) > best_len:
                best, best_len = entry, len(entry["url"])
    marked = []
    for group in groups:
        children = [{**c, "active": c is best} for c in group["children"]]
        active = group is best or any(c["active"] for c in children)
        marked.append({**group, "children": children, "active": active, "current": group is best})
    return marked


def suite(request):
    """Business name, module menu and settings links for templates/base.html."""
    user = getattr(request, "user", None)
    team_mode = bool(getattr(settings, "SUITE_TEAM", None))

    def profile():
        if team_mode and not (user and user.is_authenticated):
            # Nobody is signed in, so there's no way into the team database
            # (core.team_login): use the name saved when this computer joined.
            return SimpleNamespace(name=settings.SUITE_TEAM.get("business") or "", currency="")
        return BusinessProfile.current()  # never creates the row

    def business_name():
        found = profile()
        return found.name if found and found.name else "Orvel"

    def business_currency():
        found = profile()
        return found.currency if found else ""

    def logo_url():
        signed_in = bool(user and user.is_authenticated)
        return logo.url(None if team_mode and not signed_in else profile(), signed_in=signed_in)

    def menu():
        # A view can say which menu entry a page belongs to (an invoice's
        # page sits under "Invoices") by setting request.menu_path.
        if not hasattr(request, "_suite_menu"):
            path = getattr(request, "menu_path", None) or getattr(request, "path", "")
            request._suite_menu = mark_active(menu_for(user), path)
        return request._suite_menu

    def page_tone():
        """The colour of the module this page belongs to ("" outside modules)."""
        return next((group["tone"] for group in menu() if group["active"]), "")

    def initials():
        if not user or not user.is_authenticated:
            return ""
        name = user.get_full_name() or user.get_username()
        parts = name.split()
        return ("".join(p[0] for p in parts[:2]) if len(parts) > 1 else name[:2]).upper()

    return {
        "business_name": SimpleLazyObject(business_name),
        "user_initials": SimpleLazyObject(initials),
        "business_currency": SimpleLazyObject(business_currency),
        # The business's logo (core.logo), or "": pages fall back to the Orvel mark.
        "business_logo": SimpleLazyObject(logo_url),
        "module_menu": SimpleLazyObject(menu),
        "page_tone": SimpleLazyObject(page_tone),
        "is_owner": has_role(user, Role.OWNER) if user else False,
        "is_manager": has_role(user, Role.MANAGER) if user else False,
        "asset_version": asset_version(),
        "suite_version": SUITE_VERSION,
        "suite_website": getattr(settings, "SUITE_WEBSITE_URL", ""),
        "suite_team_available": bool(getattr(settings, "SUITE_TEAM_DIR", None)),
    }
