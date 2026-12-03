"""Team mode database grants (Phase 7 step 7).

The declarations are checked everywhere. On Postgres, each test acts as a
person's own database role (core.testing.as_database_login) and checks the
database allows what the app allows for that role, and no more. (Every
view test in the suite also runs as the signed-in person's role there:
conftest.py.)
"""

import os
from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

import pytest
from django.contrib.auth.models import Group, Permission
from django.core.management import call_command
from django.db import ProgrammingError, connection, transaction
from django.utils import timezone

from contacts import services as contacts
from core import db_access, db_grants, team_roles
from core.models import AuditEntry, BackupCode, TwoFactor, User
from core.modules import enable
from core.roles import Role, assign_role
from core.testing import as_database_login, dbname

# --- declarations (any database) ------------------------------------------------------


def test_every_table_is_declared():
    assert db_access.problems() == []


def test_an_undeclared_table_fails_the_check():
    declared = db_access.collect()
    fewer = db_access.Declarations(
        tuple(g for g in declared.grants if "crm.Stage" not in g.models),
        declared.policies,
        declared.functions,
    )
    with mock.patch.object(db_access, "collect", return_value=fewer):
        found = db_access.problems()
    assert ("core.E020") in {code for code, _ in found}
    assert any("crm_stage" in message for _, message in found)


def test_unknown_names_fail_the_check():
    bad = db_access.Declarations(
        (
            db_access.read("crm.no_such_permission", "crm.Stage"),
            db_access.read(db_access.EVERYONE, "crm.NoSuchModel"),
            db_access.read(db_access.EVERYONE, "crm.Stage", columns=["no_such_column"]),
        ),
        (),
        (),
    )
    with mock.patch.object(db_access, "collect", return_value=bad):
        codes = [code for code, _ in db_access.problems()]
    assert codes.count("core.E021") == 1 and codes.count("core.E022") == 2


def test_group_names_fit_postgres():
    long = "x" * 40
    name = db_grants.permission_group(long, "appointments.manage_appointments")
    assert len(name) <= 63 and name.startswith(f"{long}_p_appointment")
    assert name != db_grants.permission_group(long, "appointments.book_appointments")
    assert db_grants.role_group("neondb", Role.STAFF) == "neondb_staff"


def test_nothing_to_apply_outside_team_mode(db):
    if connection.vendor == "postgresql":
        with mock.patch.object(db_grants, "is_team_database", return_value=False):
            assert db_grants.apply() is False
    else:
        assert db_grants.apply() is False


# --- on Postgres ---------------------------------------------------------------------------

needs_postgres = pytest.mark.skipif(
    not (os.environ.get("DATABASE_URL") or "").startswith(("postgres://", "postgresql://")),
    reason="needs DATABASE_URL for Postgres",
)


def person(username, role):
    user = User.objects.create_user(username, password="x")
    assign_role(user, role)
    return User.objects.get(pk=user.pk)


def can(statement, params=None) -> bool:
    """Does the database let the current role run this? (A refusal is rolled back.)"""
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(statement, params)
    except ProgrammingError as error:
        if "permission denied" in str(error) or "row-level security" in str(error):
            return False
        raise
    return True


def rows(statement, params=None) -> list:
    with connection.cursor() as cursor:
        cursor.execute(statement, params)
        return cursor.fetchall()


def has_privilege(table, privilege) -> bool:
    return rows("SELECT has_table_privilege(current_user, %s, %s)", [table, privilege])[0][0]


@pytest.fixture
def everyone(db):
    for key in (
        "contacts",
        "crm",
        "orders",
        "inventory",
        "projects",
        "expenses",
        "people",
        "leave",
    ):
        enable(key)
    return {
        "owner": person("asha", Role.OWNER),
        "manager": person("kiran", Role.MANAGER),
        "staff": person("sam", Role.STAFF),
        "other": person("ravi", Role.STAFF),
    }


@needs_postgres
def test_permissions_in_the_database_match_has_perm(everyone):
    """Each role's login has a permission group exactly when Django's
    has_perm says the person has that permission."""
    for user in everyone.values():
        with as_database_login(user):
            for permission in sorted(db_access.permission_names()):
                group = db_grants.permission_group(dbname(), permission)
                held = rows("SELECT pg_has_role(current_user, %s, 'USAGE')", [group])[0][0]
                assert held == user.has_perm(permission), (user.username, permission)


@needs_postgres
def test_a_permission_taken_from_a_role_is_taken_from_the_database(everyone):
    group = db_grants.permission_group(dbname(), "leave.approve_leave")
    holds = "SELECT pg_has_role(current_user, %s, 'USAGE')"
    with as_database_login(everyone["manager"]):
        assert rows(holds, [group]) == [(True,)]
    approve = Permission.objects.get(codename="approve_leave")
    Group.objects.get(name="Manager").permissions.remove(approve)
    db_grants.apply()  # after a change to a role's permissions
    with as_database_login(User.objects.get(pk=everyone["manager"].pk)):
        assert rows(holds, [group]) == [(False,)]


@needs_postgres
def test_role_tables_for_each_role(everyone):
    """Reads and writes each role may (and may not) do on core and module tables."""
    expected = {
        # table: (privilege, roles that have it)
        "core_auditentry": [("SELECT", {"owner", "manager"}), ("INSERT", {"all"})],
        "core_businessprofile": [("SELECT", {"all"}), ("UPDATE", {"owner"})],
        "core_modulestate": [("SELECT", {"all"}), ("UPDATE", {"owner"})],
        "core_user_groups": [("SELECT", {"all"}), ("INSERT", {"owner"})],
        "core_recoverykey": [("INSERT", {"owner"})],
        "core_jobrun": [("INSERT", {"owner", "manager"})],
        "contacts_contact": [
            ("SELECT", {"all"}),
            ("INSERT", {"all"}),
            ("DELETE", {"owner", "manager"}),
        ],
        "orders_payment": [("SELECT", {"all"}), ("INSERT", {"owner", "manager"})],
        "orders_taxrate": [("UPDATE", {"owner"})],
        "inventory_product": [("SELECT", {"all"}), ("INSERT", {"owner", "manager"})],
        "inventory_stockmovement": [("UPDATE", set()), ("DELETE", set())],
        "crm_stage": [("SELECT", {"all"}), ("INSERT", {"owner", "manager"})],
        "projects_project": [("SELECT", {"all"}), ("INSERT", {"owner", "manager"})],
        "expenses_category": [("SELECT", {"all"}), ("INSERT", {"owner", "manager"})],
        "people_department": [("SELECT", {"all"}), ("INSERT", {"owner", "manager"})],
        "leave_leavetype": [("SELECT", {"all"}), ("INSERT", {"owner", "manager"})],
        "django_session": [("SELECT", set())],
        "axes_accessattempt": [("SELECT", set()), ("INSERT", set())],
    }
    for name, user in everyone.items():
        with as_database_login(user):
            for table, checks in expected.items():
                for privilege, who in checks:
                    allowed = "all" in who or name.replace("other", "staff") in who
                    assert has_privilege(table, privilege) == allowed, (name, table, privilege)


@needs_postgres
def test_staff_cant_read_password_hashes(everyone):
    staff, other = everyone["staff"], everyone["other"]
    with as_database_login(staff):
        assert not can("SELECT password FROM core_user")
        assert can("SELECT username, email FROM core_user")
        # Through the app (orvel_gate.password_of): their own hash. Other people's
        # come back empty for a real login: test_team_logins checks that.
        assert User.objects.get(pk=staff.pk).password.startswith(("md5$", "argon2"))
        assert not can("UPDATE core_user SET is_superuser = true WHERE id = %s", [staff.pk])
        changed = "UPDATE core_user SET password = 'x' WHERE id = %s RETURNING id"
        assert rows(changed, [other.pk]) == []
        assert rows(changed, [staff.pk]) == [(staff.pk,)]
    with as_database_login(everyone["owner"]):
        assert can("SELECT password FROM core_user")


@needs_postgres
def test_two_step_secrets_are_each_persons_own(everyone):
    staff, other = everyone["staff"], everyone["other"]
    for user in (staff, other):
        TwoFactor.objects.create(user=user, secret="S" * 32)
        BackupCode.objects.create(user=user, code_hash="h")
    with as_database_login(staff):
        assert rows("SELECT user_id FROM core_twofactor") == [(staff.pk,)]
        assert rows("SELECT user_id FROM core_backupcode") == [(staff.pk,)]
        assert not can(
            "INSERT INTO core_backupcode (id, created_at, updated_at, user_id, code_hash) "
            "VALUES (gen_random_uuid(), now(), now(), %s, 'h')",
            [other.pk],
        )
    with as_database_login(everyone["owner"]):
        assert len(rows("SELECT user_id FROM core_twofactor")) == 2


@needs_postgres
def test_the_audit_log_is_add_only(everyone):
    entry = AuditEntry.objects.create(action=AuditEntry.Action.UPDATE, object_type="x")
    for name in ("staff", "manager", "owner"):
        with as_database_login(everyone[name]):
            assert not can("UPDATE core_auditentry SET object_type = 'y' WHERE id = %s", [entry.pk])
            assert not can("DELETE FROM core_auditentry WHERE id = %s", [entry.pk])
            assert can(
                "INSERT INTO core_auditentry (id, created_at, updated_at, action, object_type, "
                "object_id, object_label, actor_label, changes) "
                "VALUES (gen_random_uuid(), now(), now(), 'update', 'x', '', '', '', '{}')"
            )


@needs_postgres
def test_gate_tables_stay_closed(everyone):
    for user in everyone.values():
        with as_database_login(user):
            assert not can("SELECT * FROM orvel_gate.login")
            assert not can("SELECT * FROM orvel_gate.setting")


@needs_postgres
def test_time_entries_are_each_persons_own(everyone):
    from modules.projects import services
    from modules.projects.models import Project

    staff, other, manager = everyone["staff"], everyone["other"], everyone["manager"]
    project = services.save_project(Project(name="Shop fit-out"))
    mine = services.log_time(user=staff, project=project, hours=Decimal("2"))
    theirs = services.log_time(user=other, project=project, hours=Decimal("3"))
    running = services.start_timer(user=other, project=project)
    with as_database_login(staff):
        seen = {r[0] for r in rows("SELECT id FROM projects_timeentry")}
        assert seen == {mine.pk, theirs.pk}  # logged hours, not someone's running timer
        assert can("UPDATE projects_timeentry SET note = 'mine' WHERE id = %s", [mine.pk])
        assert (
            rows("UPDATE projects_timeentry SET note = 'x' WHERE id = %s RETURNING id", [theirs.pk])
            == []
        )
        assert not can(
            "UPDATE projects_timeentry SET user_id = %s WHERE id = %s", [other.pk, mine.pk]
        )
        assert not can(
            "INSERT INTO projects_timeentry (id, created_at, updated_at, project_id, user_id, "
            "date, hours, note, billable, invoice_label) "
            "VALUES (gen_random_uuid(), now(), now(), %s, %s, now()::date, 1, '', true, '')",
            [project.pk, other.pk],
        )
        assert services.running_timer(staff) is None
        services.start_timer(user=staff, project=project)  # the app's own flow
        services.stop_timer(staff)
    with as_database_login(manager):
        seen = {r[0] for r in rows("SELECT id FROM projects_timeentry")}
        assert running.pk in seen
        assert rows(
            "UPDATE projects_timeentry SET note = 'checked' WHERE id = %s RETURNING id", [theirs.pk]
        ) == [(theirs.pk,)]


@needs_postgres
def test_expenses_are_each_recorders_own(everyone):
    from modules.expenses import services
    from modules.expenses.models import Expense

    staff, other = everyone["staff"], everyone["other"]

    def spend(user):
        return services.save_expense(
            Expense(
                date=timezone.localdate(),
                category=services.categories().first(),
                description="Milk",
                amount=Decimal("4"),
            ),
            user=user,
        )

    mine, theirs = spend(staff), spend(other)
    with as_database_login(staff):
        assert [r[0] for r in rows("SELECT id FROM expenses_expense")] == [mine.pk]
        assert list(services.expenses(user=staff)) == [mine]
        spend(staff)
    with as_database_login(everyone["manager"]):
        assert {r[0] for r in rows("SELECT id FROM expenses_expense")} >= {mine.pk, theirs.pk}


@needs_postgres
def test_people_private_details_and_documents(everyone):
    from modules.people import services
    from modules.people.models import Document, Employee, PrivateRecord

    staff, other = everyone["staff"], everyone["other"]
    sam = Employee.objects.create(name="Sam", user=staff)
    ravi = Employee.objects.create(name="Ravi", user=other)
    # Waiting to be encrypted (from before the update): rows still limited.
    PrivateRecord.objects.create(employee=sam, waiting={"personal_phone": "111"}, waiting_notes="N")
    PrivateRecord.objects.create(employee=ravi, waiting={"personal_phone": "222"})
    Document.objects.create(employee=sam, title="Contract", file="people/a.pdf")
    Document.objects.create(employee=ravi, title="Contract", file="people/b.pdf")
    with as_database_login(staff):
        assert can("SELECT name, job_title, manager_id, employment FROM people_employee")
        assert {e.name for e in services.employees()} == {"Sam", "Ravi"}
        assert rows("SELECT employee_id FROM people_privaterecord") == [(sam.pk,)]
        assert not can("SELECT waiting_notes FROM people_privaterecord")  # Managers' notes
        own = services.load_private(services.get_employee(sam.pk), staff)
        assert own.personal_phone == "111" and own.notes == ""
        assert rows("SELECT employee_id FROM people_document") == [(sam.pk,)]
        assert not can("UPDATE people_employee SET name = 'x' WHERE id = %s", [sam.pk])
        assert not can("UPDATE people_privaterecord SET details = 'x'")
        assert not can("DELETE FROM people_seal")
        assert rows("SELECT id FROM people_seal") == []  # none sealed to them
    with as_database_login(everyone["manager"]):
        full = services.load_private(services.get_employee(ravi.pk), everyone["manager"])
        assert full.personal_phone == "222"
        assert len(rows("SELECT id FROM people_privaterecord")) == 2
        assert len(rows("SELECT id FROM people_document")) == 2


@needs_postgres
def test_leave_requests_are_personal(everyone):
    from modules.leave import services
    from modules.people.models import Employee

    staff, other, manager = everyone["staff"], everyone["other"], everyone["manager"]
    boss = Employee.objects.create(name="Sam", user=staff)
    report = Employee.objects.create(name="Ravi", user=other, manager=boss)
    loner = Employee.objects.create(name="Kiran", user=manager)
    annual = services.leave_types().get(name="Annual leave")
    monday = date(2027, 3, 1)
    asked = services.request_leave(report.pk, annual, monday, monday, user=other)
    away = services.request_leave(loner.pk, annual, monday, monday, user=manager)
    services.decide(away, everyone["owner"], approve=True)
    with as_database_login(other):
        assert [r[0] for r in rows("SELECT id FROM leave_leaverequest")] == [asked.pk]
        # Who's off shows the dates of approved leave, never its kind.
        assert [r[0] for r in rows("SELECT employee_name FROM leave_timeaway")] == ["Kiran"]
        assert not can(
            "UPDATE leave_leaverequest SET status = 'approved' WHERE id = %s", [asked.pk]
        )
        assert not can(
            "INSERT INTO leave_leaverequest (id, created_at, updated_at, employee_id, "
            "employee_name, leave_type_id, starts_on, ends_on, half_day, days, reason, status, "
            "decision_note) VALUES (gen_random_uuid(), now(), now(), %s, 'Kiran', %s, "
            "'2027-04-01', '2027-04-01', false, 1, '', 'pending', '')",
            [loner.pk, annual.pk],
        )
        services.request_leave(  # the app's own flow: asking for themselves
            report.pk, annual, monday + timedelta(days=7), monday + timedelta(days=7), user=other
        )
        services.cancel(asked, other)
    with as_database_login(staff):  # Ravi's manager in People
        seen = {r[0] for r in rows("SELECT employee_id FROM leave_leaverequest")}
        assert seen == {report.pk}
        waiting = services.to_decide(staff).first()
        services.decide(waiting, staff, approve=True)
    with as_database_login(manager):  # approve_leave: everyone's
        assert len(rows("SELECT id FROM leave_leaverequest")) == 3


@needs_postgres
def test_grants_dont_drift(everyone):
    member = team_roles.member_role(dbname())
    with connection.cursor() as cursor:
        cursor.execute(f'GRANT DELETE ON core_auditentry TO "{member}"')
    db_grants.apply()
    with as_database_login(everyone["owner"]):
        assert not has_privilege("core_auditentry", "DELETE")
    call_command("db_grants", verbosity=0)  # the same, by hand


EVERYDAY_PAGES = [
    "/",
    "/contacts/",
    "/crm/",
    "/orders/invoices/",
    "/inventory/",
    "/projects/",
    "/projects/tasks/",
    "/projects/time/",
    "/projects/time/new/",
    "/expenses/",
    "/expenses/new/",
    "/appointments/",
    "/people/",
    "/leave/",
    "/leave/team/",
    "/leave/new/",
    "/leave/approvals/",
    "/settings/security/",
]
MANAGER_PAGES = ["/leave/balances/", "/reports/", "/settings/audit/", "/expenses/categories/"]
OWNER_PAGES = ["/settings/users/", "/settings/business/", "/settings/modules/", "/settings/backup/"]


@needs_postgres
@pytest.mark.parametrize(
    ("name", "pages"),
    [
        ("staff", EVERYDAY_PAGES),
        ("manager", EVERYDAY_PAGES + MANAGER_PAGES),
        ("owner", EVERYDAY_PAGES + MANAGER_PAGES + OWNER_PAGES),
    ],
)
def test_everyday_pages_work_under_each_roles_login(client, everyone, name, pages):
    from modules.people.models import Employee

    enable("appointments")
    enable("reports")
    user = everyone[name]
    Employee.objects.create(name=user.username.title(), user=user)
    contacts.create_contact(kind="company", name="Acme", is_customer=True)
    client.force_login(user)
    for page in pages:
        assert client.get(page).status_code == 200, page


@needs_postgres
def test_staff_ask_for_leave_and_log_time_through_the_app(client, everyone):
    from modules.leave.models import LeaveRequest
    from modules.people.models import Employee
    from modules.projects import services as projects
    from modules.projects.models import Project, TimeEntry

    staff = everyone["staff"]
    sam = Employee.objects.create(name="Sam", user=staff)
    project = projects.save_project(Project(name="Shop fit-out"))
    client.force_login(staff)
    from modules.leave import services as leave

    annual = leave.leave_types().get(name="Annual leave")
    response = client.post(
        "/leave/new/",
        {
            "employee": str(sam.pk),
            "leave_type": str(annual.pk),
            "starts_on": "2027-03-01",
            "ends_on": "2027-03-01",
            "reason": "",
        },
    )
    assert response.status_code == 302, response.content.decode()[:300]
    assert LeaveRequest.objects.get().status == LeaveRequest.Status.PENDING
    form = {"project": str(project.pk), "date": "2027-03-02", "hours": "2.5", "billable": "on"}
    assert client.post("/projects/time/new/", form).status_code == 302
    assert TimeEntry.objects.get().user == staff


@needs_postgres
def test_owners_back_up_everything_and_daily_jobs_run_as_managers(everyone):
    import io
    import json
    import zipfile

    from core import backup, daily
    from modules.projects import services as projects
    from modules.projects.models import Project

    projects.log_time(
        user=everyone["staff"], project=projects.save_project(Project(name="P")), hours=Decimal(1)
    )
    TwoFactor.objects.create(user=everyone["staff"], secret="S" * 32)
    with as_database_login(everyone["owner"]):
        data = io.BytesIO()
        backup.write_backup(data)
    with zipfile.ZipFile(data) as archive:
        rows_ = json.loads(archive.read(backup.DATA))
    models = {row["model"] for row in rows_}
    assert {"core.user", "core.twofactor", "projects.timeentry"} <= models
    assert all(row["fields"].get("password", "x") for row in rows_ if row["model"] == "core.user")
    with as_database_login(everyone["manager"]):
        daily.run(force=True)


@needs_postgres
def test_the_database_change_log_is_add_only_and_for_owners(everyone):
    from dbaudit.models import Change

    for name, user in everyone.items():
        with as_database_login(user):
            assert has_privilege("dbaudit_change", "SELECT") == (name == "owner"), name
            for privilege in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
                assert not has_privilege("dbaudit_change", privilege), (name, privilege)
            assert not can("DELETE FROM dbaudit_change")
    before = Change.objects.filter(table_name="contacts_contact").count()
    with as_database_login(everyone["staff"]):  # their changes are still logged
        contacts.create_contact(kind="company", name="Acme", is_customer=True)
    assert Change.objects.filter(table_name="contacts_contact").count() == before + 1


@needs_postgres
def test_uploaded_files_are_written_by_those_who_upload(everyone):
    for user in everyone.values():  # every role records expenses, with receipts
        with as_database_login(user):
            assert has_privilege("filestore_storedfile", "SELECT")
            assert has_privilege("filestore_storedfile", "INSERT")
    staff_without_receipts = person("lee", Role.STAFF)
    Group.objects.get(name="Staff").permissions.remove(
        Permission.objects.get(codename="record_expenses")
    )
    db_grants.apply()
    with as_database_login(User.objects.get(pk=staff_without_receipts.pk)):
        assert has_privilege("filestore_storedfile", "SELECT")
        assert not has_privilege("filestore_storedfile", "INSERT")
