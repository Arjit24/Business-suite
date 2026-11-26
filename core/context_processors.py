from django.conf import settings
from django.utils.functional import SimpleLazyObject

from core.models import BusinessProfile
from core.modules import menu_for
from core.roles import Role, has_role


def asset_version() -> str:
    """Changes whenever the suite's own stylesheet changes, so browsers and the
    desktop window fetch the new one after an update instead of a cached copy."""
    try:
        return str(int((settings.BASE_DIR / "static/suite/suite.css").stat().st_mtime))
    except OSError:
        return "0"


def suite(request):
    """Business name, module menu and settings links for templates/base.html."""
    user = getattr(request, "user", None)

    def business_name():
        profile = BusinessProfile.objects.only("name").first()  # never creates the row
        return profile.name if profile and profile.name else "Business Suite"

    def menu():
        path = getattr(request, "path", "")
        return [{**item, "active": path.startswith(item["url"])} for item in menu_for(user)]

    return {
        "business_name": SimpleLazyObject(business_name),
        "module_menu": SimpleLazyObject(menu),
        "is_owner": has_role(user, Role.OWNER) if user else False,
        "is_manager": has_role(user, Role.MANAGER) if user else False,
        "asset_version": asset_version(),
    }
