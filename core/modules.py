"""Module registry: find module manifests, switch modules on and off.

Each switchable module is a Django app with a `module.py` that defines
`manifest = ModuleManifest(...)`. Every module app is always installed; whether
it is *on* for this business is stored in `core.ModuleState` (off by default).

- `enable(key)` refuses while a dependency is off; `disable(key)` refuses while
  a module that depends on it is on. Both are audited (ModuleState is Audited).
- `ModuleGuardMiddleware` answers 404 for every URL of a module that is off.
  A module's URLs are found by namespace: `module_urlpatterns()` mounts each
  module's `urls.py` at `/<key>/` under the namespace `<key>`.
- Manifest permissions become Django permissions (`"<app_label>.<codename>"`)
  after every `migrate`, attached to a per-module content type. A new
  permission is granted to the role groups from its `default_role` up.
- The system check `core.E010`–`E016` flags bad manifests (E016: kind and hooks).
"""

import importlib
import importlib.util
import re
from dataclasses import dataclass, field
from functools import cache
from typing import NamedTuple

from django.apps import AppConfig, apps
from django.db import transaction
from django.http import Http404
from django.urls import include, path
from django.utils.module_loading import import_string

from core.roles import Role

KEY_PATTERN = re.compile(r"[a-z][a-z0-9_]*")
# The key is also the URL prefix, so it can't clash with the suite's own paths.
RESERVED_KEYS = frozenset(
    {"accounts", "admin", "core", "guide", "healthz", "media", "settings", "static"}
)


class ModulePermission(NamedTuple):
    codename: str  # "view_orders" → checked as "<app_label>.view_orders"
    name: str  # "Can view orders"
    # Roles from this one up get the permission when it is first created.
    # Owners can change who has it afterwards; later migrates don't undo that.
    default_role: Role = Role.OWNER


@dataclass(frozen=True)
class MenuItem:
    """A sidebar entry. A top-level item is a group with an icon; its
    `children` are the pages listed under it when it is opened."""

    label: str
    url_name: str  # namespaced, e.g. "crm:index"
    permission: str = ""  # codename from the manifest's permissions, if any
    icon: str = ""  # a name from static/vendor/lucide/sprite.svg
    url_args: tuple = ()
    children: tuple["MenuItem", ...] = ()
    # The colour of this entry (a key in suite.css's tone list); defaults to the
    # module's key, so each module has its own colour. Orders' Purchases uses
    # "purchases" to look different from its Sales.
    tone: str = ""

    def all_items(self):
        yield self
        for child in self.children:
            yield from child.all_items()


# The dashboard's parts, top to bottom: (key, heading, what it's about).
DASHBOARD_SECTIONS = (
    ("overview", "At a glance", "Money in and out across the business"),
    ("sales", "Sales", "From the first conversation to money in the bank"),
    ("operations", "Operations", "Stock, projects, bookings and spending"),
    ("team", "Team", "People and time off"),
    ("more", "More", ""),
)


@dataclass(frozen=True)
class ModuleManifest:
    key: str  # stable id, also the URL prefix and namespace: "crm"
    name: str  # shown to people: "CRM"
    version: str
    description: str = ""
    depends_on: tuple[str, ...] = ()
    menus: tuple[MenuItem, ...] = ()
    permissions: tuple[ModulePermission, ...] = ()
    dashboard_widget: str = ""  # template name, rendered on the dashboard (step 10)
    dashboard_stats: str = ""  # template with .stat tiles for the row at the top of the dashboard
    quick_actions: tuple[MenuItem, ...] = ()  # "New invoice" and the like, on the dashboard
    # Which part of the dashboard its numbers and widgets go in: a key of
    # DASHBOARD_SECTIONS.
    dashboard_section: str = "more"
    dashboard_order: int = 100  # lower comes first within its section
    # "module" (a part of the suite) or "plugin" (an add-on in plugins/, e.g. a
    # country's tax rules). Both switch on and off the same way.
    kind: str = "module"
    # Extension points this app answers: {hook name: "dotted.path.to.function"}.
    # Hook names and what they're called with are in core.hooks.HOOKS.
    hooks: dict = field(default_factory=dict, hash=False)


@dataclass(frozen=True)
class Discovered:
    app_config: AppConfig
    manifest: object  # a ModuleManifest when the module.py is correct
    problems: tuple[str, ...] = field(default=())


class ModuleError(ValueError):
    """A module can't be switched on or off; the message says why."""


# --- discovery --------------------------------------------------------------


def discover() -> list[Discovered]:
    """Every installed app that has a module.py, in INSTALLED_APPS order."""
    found = []
    for config in apps.get_app_configs():
        name = f"{config.name}.module"
        if importlib.util.find_spec(name) is None:
            continue
        manifest = getattr(importlib.import_module(name), "manifest", None)
        found.append(Discovered(config, manifest))
    return found


@cache
def _registry() -> dict[str, Discovered]:
    registry = {}
    for item in discover():
        if isinstance(item.manifest, ModuleManifest):
            registry.setdefault(item.manifest.key, item)
    return registry


def manifests() -> list[ModuleManifest]:
    return [item.manifest for item in _registry().values()]


def get_manifest(key: str) -> ModuleManifest:
    try:
        return _registry()[key].manifest
    except KeyError:
        raise ModuleError(f"There is no module called '{key}'.") from None


def app_label_for(key: str) -> str:
    get_manifest(key)
    return _registry()[key].app_config.label


# --- on / off ---------------------------------------------------------------


def enabled_keys() -> set[str]:
    from core.models import ModuleState
    from core.request_cache import cached

    def read():
        known = _registry().keys()
        on = ModuleState.objects.filter(enabled=True).values_list("key", flat=True)
        return frozenset(key for key in on if key in known)

    return set(cached("enabled_modules", read))  # read once per request


def is_enabled(key: str) -> bool:
    return key in enabled_keys()


def enabled_manifests() -> list[ModuleManifest]:
    on = enabled_keys()
    return [m for m in manifests() if m.key in on]


def _names(keys) -> str:
    return ", ".join(get_manifest(k).name for k in sorted(keys))


@transaction.atomic
def enable(key: str) -> None:
    """Switch a module on. Its dependencies must already be on."""
    manifest = get_manifest(key)
    on = enabled_keys()
    missing = [dep for dep in manifest.depends_on if dep not in on]
    if missing:
        raise ModuleError(f"Turn on {_names(missing)} before {manifest.name}.")
    _set(key, True)


@transaction.atomic
def disable(key: str) -> None:
    """Switch a module off. Nothing that depends on it may be on."""
    manifest = get_manifest(key)
    on = enabled_keys()
    dependents = [m.key for m in manifests() if key in m.depends_on and m.key in on]
    if dependents:
        raise ModuleError(f"Turn off {_names(dependents)} before {manifest.name}.")
    _set(key, False)


def _set(key: str, enabled: bool) -> None:
    from core.models import ModuleState

    state = ModuleState.objects.select_for_update().filter(key=key).first()
    if state is None:
        if enabled:  # a missing row already means off
            ModuleState.objects.create(key=key, enabled=True)  # Audited: one create entry
    elif state.enabled != enabled:
        state.enabled = enabled
        state.save()  # Audited: logs {"enabled": [old, new]}


# --- URLs and the guard -----------------------------------------------------


def module_urlpatterns():
    """Mount each module's urls.py at /<key>/ with namespace <key>."""
    patterns = []
    for key, item in _registry().items():
        urls = f"{item.app_config.name}.urls"
        if importlib.util.find_spec(urls) is not None:
            patterns.append(path(f"{key}/", include((urls, key), namespace=key)))
    return patterns


class ModuleGuardMiddleware:
    """404 for any URL that belongs to a module that is switched off."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        match = request.resolver_match
        key = match.namespaces[0] if match and match.namespaces else None
        if key in _registry() and not is_enabled(key):
            raise Http404("This module is switched off.")
        return None


# --- permissions ------------------------------------------------------------

PERMISSION_CONTENT_MODEL = "module"


def sync_permissions(**kwargs) -> None:
    """Create the Django permissions each manifest declares (idempotent).

    Modules may have no models, so permissions hang off a per-module content
    type (app_label=<module app>, model="module"). `using` is the database
    that was migrated (another one when team mode moves data in).
    """
    from django.contrib.auth.models import Group, Permission
    from django.contrib.contenttypes.models import ContentType
    from django.db import DEFAULT_DB_ALIAS

    using = kwargs.get("using") or DEFAULT_DB_ALIAS
    groups = {
        g.name: g for g in Group.objects.using(using).filter(name__in=[r.group_name for r in Role])
    }
    for item in _registry().values():
        content_type, _ = ContentType.objects.db_manager(using).get_or_create(
            app_label=item.app_config.label, model=PERMISSION_CONTENT_MODEL
        )
        for codename, name, default_role in item.manifest.permissions:
            perm, created = Permission.objects.db_manager(using).get_or_create(
                content_type=content_type, codename=codename, defaults={"name": name}
            )
            if created:
                for role in Role:
                    if role >= default_role and role.group_name in groups:
                        groups[role.group_name].permissions.add(perm)
            elif perm.name != name:
                perm.name = name
                perm.save(using=using, update_fields=["name"])


def on_post_migrate(sender, **kwargs):
    # post_migrate fires once per app; run once, when core's turn comes.
    if sender.name == "core":
        sync_permissions(using=kwargs.get("using"))


# --- manifest problems (system check) ---------------------------------------


def manifest_errors(found: list[Discovered]):
    """(id, message) pairs for every problem in the discovered manifests."""
    errors = []
    valid = []
    for item in found:
        where = f"{item.app_config.name}.module"
        if not isinstance(item.manifest, ModuleManifest):
            errors.append(("core.E010", f"{where} must define `manifest = ModuleManifest(...)`."))
            continue
        if not KEY_PATTERN.fullmatch(item.manifest.key):
            errors.append(
                (
                    "core.E011",
                    f"{where}: key '{item.manifest.key}' must be lowercase letters, "
                    "digits and underscores, starting with a letter.",
                )
            )
        elif item.manifest.key in RESERVED_KEYS:
            errors.append(("core.E011", f"{where}: key '{item.manifest.key}' is reserved."))
        valid.append(item.manifest)

    seen = {}
    for m in valid:
        if m.key in seen:
            errors.append(("core.E012", f"Two modules use the key '{m.key}'."))
        seen.setdefault(m.key, m)

    for m in valid:
        for dep in m.depends_on:
            if dep not in seen:
                errors.append(("core.E013", f"Module '{m.key}' depends on unknown module '{dep}'."))

    for m in valid:
        codenames = {p.codename for p in m.permissions}
        for item in (i for menu in (*m.menus, *m.quick_actions) for i in menu.all_items()):
            if item.permission and item.permission not in codenames:
                errors.append(
                    (
                        "core.E015",
                        f"Module '{m.key}' menu '{item.label}' uses permission "
                        f"'{item.permission}', which the manifest doesn't declare.",
                    )
                )

    from core.hooks import HOOKS

    for m in valid:
        if m.kind not in ("module", "plugin"):
            errors.append(("core.E016", f"Module '{m.key}' has unknown kind '{m.kind}'."))
        if m.dashboard_section not in {key for key, *_ in DASHBOARD_SECTIONS}:
            errors.append(
                (
                    "core.E017",
                    f"Module '{m.key}' puts its dashboard in unknown section "
                    f"'{m.dashboard_section}'.",
                )
            )
        for name, target in m.hooks.items():
            if name not in HOOKS:
                errors.append(("core.E016", f"Module '{m.key}' answers unknown hook '{name}'."))
                continue
            try:
                import_string(target)
            except ImportError as error:
                errors.append(("core.E016", f"Module '{m.key}' hook '{name}': {error}"))

    for cycle in _cycles(seen):
        errors.append(
            ("core.E014", f"Modules depend on each other in a loop: {' → '.join(cycle)}.")
        )
    return errors


def _cycles(by_key: dict[str, ModuleManifest]) -> list[list[str]]:
    """Each dependency loop once, e.g. [["a", "b", "a"]]."""
    cycles, done = [], set()

    def visit(key, trail):
        if key in trail:
            loop = trail[trail.index(key) :] + [key]
            if frozenset(loop) not in done:
                done.add(frozenset(loop))
                cycles.append(loop)
            return
        if key not in by_key:
            return
        for dep in by_key[key].depends_on:
            visit(dep, trail + [key])

    for key in sorted(by_key):
        visit(key, [])
    return cycles


# --- navigation -------------------------------------------------------------


def quick_actions_for(user) -> list[dict]:
    """Shortcuts of enabled modules that `user` may use: [{"label", "url", "icon"}]."""
    from django.urls import NoReverseMatch, reverse

    if user is None or not user.is_authenticated:
        return []
    found = []
    for manifest in enabled_manifests():
        label = app_label_for(manifest.key)
        for item in manifest.quick_actions:
            if item.permission and not user.has_perm(f"{label}.{item.permission}"):
                continue
            try:
                found.append(
                    {
                        "label": item.label,
                        "url": reverse(item.url_name, args=item.url_args),
                        "icon": item.icon or "plus",
                        "tone": item.tone or manifest.key,
                    }
                )
            except NoReverseMatch:
                continue
    return found


def menu_for(user) -> list[dict]:
    """Sidebar groups of enabled modules that `user` may see:
    [{"label", "url", "icon", "key", "children": [{"label", "url"}]}]."""
    from django.urls import NoReverseMatch, reverse

    if user is None or not user.is_authenticated:
        return []

    def allowed(item, label):
        return not item.permission or user.has_perm(f"{label}.{item.permission}")

    def url(item):
        try:
            return reverse(item.url_name, args=item.url_args)
        except NoReverseMatch:
            return None  # the check (core.E015) reports a bad permission; tests catch names

    groups = []
    for manifest in enabled_manifests():
        label = app_label_for(manifest.key)
        for item in manifest.menus:
            if not allowed(item, label) or not (top := url(item)):
                continue
            children = [
                {"label": child.label, "url": child_url}
                for child in item.children
                if allowed(child, label) and (child_url := url(child))
            ]
            groups.append(
                {
                    "label": item.label,
                    "url": top,
                    "icon": item.icon or "layers",
                    "key": manifest.key,
                    "kind": manifest.kind,
                    "tone": item.tone or manifest.key,
                    "children": children,
                }
            )
    return groups
