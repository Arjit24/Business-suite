from types import SimpleNamespace

import pytest
from django.contrib.auth.models import Permission
from django.core.management import call_command

from core import modules
from core.models import AuditEntry, ModuleState, User
from core.modules import Discovered, ModuleError, ModuleManifest, disable, enable, is_enabled
from core.roles import Role, assign_role

pytestmark = pytest.mark.django_db

STUBS = {
    "contacts",
    "crm",
    "orders",
    "inventory",
    "projects",
    "expenses",
    "appointments",
    "people",
    "leave",
    "reports",
    "india_gst",
}


# --- discovery --------------------------------------------------------------


def test_stub_manifests_found():
    assert {m.key for m in modules.manifests()} == STUBS
    assert modules.get_manifest("orders").depends_on == ("contacts",)
    assert modules.app_label_for("crm") == "crm"


def test_unknown_module():
    with pytest.raises(ModuleError, match="no module called 'nope'"):
        enable("nope")


def test_everything_starts_off():
    assert modules.enabled_keys() == set()


# --- dependency rules -------------------------------------------------------


def test_cannot_enable_before_dependency():
    with pytest.raises(ModuleError, match="Turn on Contacts before Orders"):
        enable("orders")
    assert not is_enabled("orders")


def test_enable_after_dependency():
    enable("contacts")
    enable("orders")
    assert modules.enabled_keys() == {"contacts", "orders"}
    assert [m.key for m in modules.enabled_manifests()] == ["contacts", "orders"]


def test_cannot_disable_while_dependents_are_on():
    enable("contacts")
    enable("orders")
    enable("crm")
    with pytest.raises(ModuleError, match="Turn off CRM, Orders before Contacts"):
        disable("contacts")
    assert is_enabled("contacts")


def test_disable_after_dependents_are_off():
    enable("contacts")
    enable("orders")
    disable("orders")
    disable("contacts")
    assert modules.enabled_keys() == set()


def test_enable_and_disable_are_idempotent():
    enable("inventory")
    enable("inventory")
    disable("projects")  # never switched on: nothing to write
    assert ModuleState.objects.filter(key="inventory", enabled=True).count() == 1
    assert not ModuleState.objects.filter(key="projects").exists()


# --- audited ----------------------------------------------------------------


def test_switching_is_audited():
    enable("inventory")
    enable("inventory")  # no change, no entry
    disable("inventory")
    entries = AuditEntry.objects.filter(object_type="core.modulestate").order_by("created_at")
    assert [(e.action, e.changes.get("enabled")) for e in entries] == [
        ("create", [None, True]),
        ("update", [True, False]),
    ]
    assert {e.object_label for e in entries} == {"inventory"}


# --- URL guard --------------------------------------------------------------


@pytest.fixture
def signed_in(client):
    client.force_login(User.objects.create_user("asha"))
    return client


def test_switched_off_module_urls_are_404(signed_in):
    for key in STUBS:
        assert signed_in.get(f"/{key}/").status_code == 404, key


def test_switched_on_module_urls_work(client):
    user = User.objects.create_user("asha")
    assign_role(user, Role.STAFF)
    client.force_login(user)
    signed_in = client
    enable("contacts")
    enable("projects")
    response = signed_in.get("/projects/")
    assert response.status_code == 200
    assert b"Projects" in response.content
    disable("projects")
    assert signed_in.get("/projects/").status_code == 404


def test_module_urls_still_need_login(client):
    enable("inventory")
    response = client.get("/inventory/")
    assert response.status_code == 302
    assert response.url.startswith("/accounts/login/")


# --- permissions ------------------------------------------------------------


def test_manifest_permissions_created():
    for manifest in modules.manifests():
        label = modules.app_label_for(manifest.key)
        for codename, name, _role in manifest.permissions:
            perm = Permission.objects.get(content_type__app_label=label, codename=codename)
            assert perm.name == name


def test_permissions_usable_with_has_perm():
    user = User.objects.create_user("ravi")
    user.user_permissions.add(Permission.objects.get(codename="view_orders"))
    user = User.objects.get(pk=user.pk)  # fresh permission cache
    assert user.has_perm("orders.view_orders")
    assert not user.has_perm("orders.manage_orders")


def test_sync_permissions_is_idempotent():
    before = Permission.objects.count()
    modules.sync_permissions()
    call_command("migrate", verbosity=0)
    assert Permission.objects.count() == before


# --- system check -----------------------------------------------------------


def fake(key, *deps, app="fake"):
    config = SimpleNamespace(name=f"modules.{app}")
    return Discovered(config, ModuleManifest(key=key, name=key, version="1", depends_on=deps))


def codes(found):
    return [code for code, _ in modules.manifest_errors(found)]


def test_check_passes_for_installed_modules():
    assert modules.manifest_errors(modules.discover()) == []


def test_check_finds_unknown_dependency():
    assert codes([fake("orders", "contacts")]) == ["core.E013"]


def test_check_finds_cycle():
    errors = modules.manifest_errors([fake("a", "b"), fake("b", "c"), fake("c", "a")])
    assert [code for code, _ in errors] == ["core.E014"]
    assert "a → b → c → a" in errors[0][1]


def test_check_finds_self_dependency():
    assert codes([fake("a", "a")]) == ["core.E014"]


def test_check_finds_duplicate_key():
    assert codes([fake("crm", app="one"), fake("crm", app="two")]) == ["core.E012"]


@pytest.mark.parametrize("key", ["CRM", "1crm", "my-crm", "admin", "settings"])
def test_check_finds_bad_key(key):
    assert codes([fake(key)]) == ["core.E011"]


def test_check_finds_missing_manifest():
    found = [Discovered(SimpleNamespace(name="modules.broken"), None)]
    assert codes(found) == ["core.E010"]


@pytest.mark.parametrize(
    ("role", "allowed"),
    [
        (None, set()),
        (Role.STAFF, {"orders.view_orders"}),
        (Role.MANAGER, {"orders.view_orders", "orders.manage_orders"}),
        (Role.OWNER, {"orders.view_orders", "orders.manage_orders"}),
    ],
)
def test_default_roles_get_permissions(role, allowed):
    user = User.objects.create_user("ravi")
    assign_role(user, role)
    user = User.objects.get(pk=user.pk)
    assert {
        p for p in ("orders.view_orders", "orders.manage_orders") if user.has_perm(p)
    } == allowed


def test_later_migrate_keeps_owner_changes():
    from django.contrib.auth.models import Group

    staff = Group.objects.get(name="Staff")
    staff.permissions.remove(Permission.objects.get(codename="view_orders"))
    modules.sync_permissions()
    assert not staff.permissions.filter(codename="view_orders").exists()


def test_check_finds_menu_with_undeclared_permission():
    from core.modules import MenuItem

    manifest = ModuleManifest(
        key="a", name="A", version="1", menus=(MenuItem("A", "a:index", "view_a"),)
    )
    assert codes([Discovered(SimpleNamespace(name="modules.a"), manifest)]) == ["core.E015"]


def test_check_finds_unknown_dashboard_section():
    manifest = ModuleManifest(key="a", name="A", version="1", dashboard_section="nowhere")
    assert codes([Discovered(SimpleNamespace(name="modules.a"), manifest)]) == ["core.E017"]
