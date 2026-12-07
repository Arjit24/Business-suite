"""Who may read and write which tables: declarations for team mode's grants.

In team mode every person connects to the shared Postgres database as their
own login (core.team_roles), so the database itself must allow only what the
app allows (Phase 7 step 7). Each app says so in a `db_access.py` next to its
models (and its `module.py`):

    from core.db_access import EVERYONE, Policy, read, write
    from core.roles import Role

    grants = [
        read("orders.view_orders", "orders.Document", "orders.DocumentLine"),
        write("orders.manage_orders", "orders.Document", "orders.DocumentLine"),
        read(Role.MANAGER, "core.AuditEntry"),
        grant(EVERYONE, ["INSERT"], "core.AuditEntry"),
    ]
    policies = [Policy("projects.TimeEntry", "own_writes", "UPDATE", using="user_id = {me}")]
    functions = ["CREATE OR REPLACE FUNCTION … $$ … $$"]

- Who: `EVERYONE` (every person's login), a `Role` (that role and the roles
  above it), a manifest permission `"<app_label>.<codename>"` (whoever has it,
  as Django's `has_perm` decides: through their role's group), or `NOBODY`
  (only the admin login: migrations, restores).
- What: model labels (`"app_label.Model"`, also `"core.User_groups"` for a
  many-to-many table), or a table name without a model (`"django_migrations"`);
  `columns=` limits the grant to those columns.
- Owners also read every declared table, since backups copy everything.
- Policies are row-level security, written in SQL with `{me}` (the user id of
  the login running the query), `{employee}`/`{reports}` style helpers that an
  app's `functions` define, `{perm[app.codename]}` and `{role[manager]}`
  (true when the login has that permission or role). A table with policies
  shows a row only when one of them allows it, so declare a policy for every
  kind of access the table needs.
- `functions` are SQL run before the policies (helpers they call); they are
  formatted the same way, so double any literal braces.

`manage.py db_grants` (core.db_grants) turns all of this into Postgres group
roles, grants and policies, and runs after every `migrate` in team mode. The
system check (core.E020–E022) fails when a table has no declaration.
"""

import importlib
import importlib.util
from dataclasses import dataclass, field
from functools import cache

from django.apps import apps
from django.core import checks

from core.roles import Role

EVERYONE = "everyone"
NOBODY = "nobody"

READ = ("SELECT",)
WRITE = ("SELECT", "INSERT", "UPDATE", "DELETE")
PRIVILEGES = frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"})
COMMANDS = frozenset({"ALL", "SELECT", "INSERT", "UPDATE", "DELETE"})


@dataclass(frozen=True)
class Grant:
    to: object  # EVERYONE, NOBODY, a Role, or "app_label.codename"
    privileges: tuple[str, ...]
    models: tuple[str, ...]
    columns: tuple[str, ...] = ()
    source: str = field(default="", compare=False)


@dataclass(frozen=True)
class Policy:
    model: str
    name: str
    command: str = "ALL"
    using: str = ""
    check: str = ""
    source: str = field(default="", compare=False)


def grant(to, privileges, *models, columns=()) -> Grant:
    return Grant(to, tuple(p.upper() for p in privileges), tuple(models), tuple(columns))


def read(to, *models, columns=()) -> Grant:
    return grant(to, READ, *models, columns=columns)


def write(to, *models, columns=()) -> Grant:
    return grant(to, WRITE, *models, columns=columns)


@dataclass(frozen=True)
class Declarations:
    grants: tuple[Grant, ...]
    policies: tuple[Policy, ...]
    functions: tuple[str, ...]


@cache
def collect() -> Declarations:
    """Every installed app's db_access.py, in INSTALLED_APPS order."""
    grants, policies, functions = [], [], []
    for config in apps.get_app_configs():
        name = f"{config.name}.db_access"
        if importlib.util.find_spec(name) is None:
            continue
        found = importlib.import_module(name)
        grants += [_with_source(g, name) for g in getattr(found, "grants", ())]
        policies += [_with_source(p, name) for p in getattr(found, "policies", ())]
        functions += list(getattr(found, "functions", ()))
    return Declarations(tuple(grants), tuple(policies), tuple(functions))


def _with_source(item, source):
    return type(item)(**{**item.__dict__, "source": source})


def model_for(label: str):
    """The model for "app_label.Model", or None."""
    try:
        return apps.get_model(label)
    except (LookupError, ValueError):
        return None


def table_models() -> list:
    """Every model with its own table, many-to-many tables included."""
    return [
        m
        for m in apps.get_models(include_auto_created=True)
        if not m._meta.proxy and not m._meta.swapped
    ]


def declared_tables() -> set[str]:
    found = set()
    for item in (*collect().grants, *collect().policies):
        for label in getattr(item, "models", None) or (item.model,):
            model = model_for(label)
            if model is not None:
                found.add(model._meta.db_table)
    return found


def permission_names() -> set[str]:
    from core.modules import _registry

    return {
        f"{item.app_config.label}.{p.codename}"
        for item in _registry().values()
        for p in item.manifest.permissions
    }


def problems() -> list[tuple[str, str]]:
    """(id, message) for every declaration problem."""
    found = []
    known = permission_names()
    declarations = collect()
    for g in declarations.grants:
        where = g.source or "db_access"
        if not (g.to in (EVERYONE, NOBODY) or isinstance(g.to, Role) or g.to in known):
            found.append(("core.E021", f"{where}: '{g.to}' is no role or manifest permission."))
        if not g.privileges or not set(g.privileges) <= PRIVILEGES:
            found.append(("core.E021", f"{where}: unknown privileges {g.privileges}."))
        for label in g.models:
            if "." not in label:
                continue  # a table without a model
            model = model_for(label)
            if model is None:
                found.append(("core.E022", f"{where}: there is no model '{label}'."))
                continue
            columns = {f.column for f in model._meta.concrete_fields}
            for column in g.columns:
                if column not in columns:
                    found.append(("core.E022", f"{where}: {label} has no column '{column}'."))
    for p in declarations.policies:
        where = p.source or "db_access"
        if model_for(p.model) is None:
            found.append(("core.E022", f"{where}: there is no model '{p.model}'."))
        if p.command not in COMMANDS or not (p.using or p.check):
            found.append(("core.E021", f"{where}: policy '{p.name}' needs a command and SQL."))
    declared = declared_tables()
    for model in table_models():
        if model._meta.db_table not in declared:
            found.append(
                (
                    "core.E020",
                    f"Table {model._meta.db_table} ({model._meta.label}) has no declared "
                    "database access: add it to its app's db_access.py (NOBODY for none).",
                )
            )
    return found


@checks.register()
def check_declarations(app_configs=None, **kwargs):
    return [checks.Error(message, id=code) for code, message in problems()]


# --- core's own tables, and Django's ----------------------------------------------------
# (collect() imports each app's db_access; for core that's this module.)

USER_PUBLIC_COLUMNS = (
    "id",
    "created_at",
    "updated_at",
    "username",
    "first_name",
    "last_name",
    "email",
    "is_superuser",
    "is_staff",
    "is_active",
    "date_joined",
    "last_login",
    "must_change_password",
    "orvel_member_id",  # the accounts server's random id, not a secret
)
# What a person changes on their own row: signing in, their own password.
# The password is read through orvel_gate.password_of (core.db_backends.team).
USER_OWN_COLUMNS = ("password", "last_login", "must_change_password", "updated_at")

SHARED_SETTING_PUBLIC_COLUMNS = ("id", "created_at", "updated_at", "name", "value", "status")

grants = [
    # Every page: the business, which modules are on, who has which role.
    # Signing in checks the database's migrations (core.schema_guard).
    read(
        EVERYONE,
        "django_migrations",
        "core.BusinessProfile",
        "core.ModuleState",
        "auth.Group",
        "auth.Permission",
        "auth.Group_permissions",
        "contenttypes.ContentType",
        "core.User_groups",
        "core.User_user_permissions",
    ),
    # Made on first use (one row only: `singleton`).
    grant(EVERYONE, ["INSERT"], "core.BusinessProfile"),
    read(EVERYONE, "core.User", columns=USER_PUBLIC_COLUMNS),
    grant(EVERYONE, ["UPDATE"], "core.User", columns=USER_OWN_COLUMNS),
    # The app's audit log: everyone adds to it, Owners and Managers read it.
    grant(EVERYONE, ["INSERT"], "core.AuditEntry"),
    read(Role.MANAGER, "core.AuditEntry"),
    # Two-step sign-in: each person's own (row-level security below).
    write(EVERYONE, "core.TwoFactor", "core.BackupCode"),
    read(EVERYONE, "core.RecoveryKey"),  # the Security page says whether you have one
    # Each person's key pair (core.user_keys): public halves for everyone (to
    # seal data to someone); the locked private halves only their own (below).
    # Owners make them for others (a new account, a reset).
    write(EVERYONE, "core.UserKey", "core.KeyWrap"),
    # The business's logo (core.logo): Owners and Managers change it.
    grant(Role.MANAGER, ["UPDATE"], "core.BusinessProfile", columns=("logo", "updated_at")),
    # Daily jobs run as a Manager, backups as an Owner.
    write(Role.MANAGER, "core.JobRun"),
    # Owners' settings pages.
    write(
        Role.OWNER,
        "core.User",
        "core.User_groups",
        "core.User_user_permissions",
        "core.BusinessProfile",
        "core.ModuleState",
        "core.RecoveryKey",
        "admin.LogEntry",
    ),
    # Invites to the team: made and cancelled by Owners. A new computer uses
    # one through orvel_gate.use_invite (SECURITY DEFINER), not the table.
    write(Role.OWNER, "core.TeamInvite"),
    # Email and cloud-backup settings (core.shared_settings): Owners only,
    # except the email row's plain settings (who it's from, the reminder
    # choices), which every page that emails shows and the daily jobs need.
    # The mail password and storage keys are in `secret`: Owners only.
    read(EVERYONE, "core.SharedSetting", columns=SHARED_SETTING_PUBLIC_COLUMNS),
    write(Role.OWNER, "core.SharedSetting"),
    # Emails waiting for an Owner's computer (core.mailer): the daily jobs
    # (Managers) add them; so does emailing a document (orders/db_access.py).
    grant(Role.MANAGER, ["INSERT"], "core.OutgoingEmail"),
    write(Role.OWNER, "core.OutgoingEmail"),
    # Team mode keeps sessions and sign-in failures on each computer.
    write(NOBODY, "sessions.Session"),
    write(
        NOBODY,
        "axes.AccessAttempt",
        "axes.AccessFailureLog",
        "axes.AccessAttemptExpiration",
        "axes.AccessLog",
    ),
]

OWN_OR_OWNER = "user_id = {me} OR {role[owner]}"

policies = [
    Policy("core.User", "everyone_reads", "SELECT", using="true"),
    Policy("core.User", "own_row", "UPDATE", using="id = {me} OR {role[owner]}"),
    Policy("core.User", "owners", "ALL", using="{role[owner]}"),
    Policy("core.TwoFactor", "own", "ALL", using=OWN_OR_OWNER),
    Policy("core.BackupCode", "own", "ALL", using=OWN_OR_OWNER),
    Policy("core.RecoveryKey", "own", "ALL", using=OWN_OR_OWNER),
    Policy("core.UserKey", "everyone_reads", "SELECT", using="true"),
    Policy("core.UserKey", "own", "ALL", using=OWN_OR_OWNER),
    Policy(
        "core.KeyWrap",
        "own",
        "ALL",
        using="key_id IN (SELECT k.id FROM {schema}.core_userkey AS k WHERE k.user_id = {me}) "
        "OR {role[owner]}",
    ),
    Policy("core.SharedSetting", "email_row", "SELECT", using="name = 'email'"),
    Policy("core.SharedSetting", "owners", "ALL", using="{role[owner]}"),
    # Whoever adds one is named as asking for it, never someone else.
    Policy("core.OutgoingEmail", "ask_as_self", "INSERT", check="asked_by_id = {me}"),
    Policy("core.OutgoingEmail", "owners", "ALL", using="{role[owner]}"),
]
