from datetime import timedelta
from decimal import Decimal as D

import pytest
from django.utils import timezone

from contacts import services as contacts
from core.models import AuditEntry, BusinessProfile, User
from core.modules import disable, enable
from core.roles import Role, assign_role
from modules.projects import services
from modules.projects.models import Project, Task, TimeEntry

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def modules_on():
    enable("contacts")
    enable("orders")
    enable("projects")
    profile = BusinessProfile.get()
    profile.name, profile.currency = "Asha Studio", "EUR"
    profile.save()


@pytest.fixture
def asha():
    user = User.objects.create_user("asha", first_name="Asha")
    assign_role(user, Role.MANAGER)
    return User.objects.get(pk=user.pk)


@pytest.fixture
def customer():
    return contacts.create_contact(kind="company", name="Acme Traders", is_customer=True)


@pytest.fixture
def site(customer):
    return services.save_project(
        Project(name="New website", code="WEB", contact=customer, hourly_rate=D("80"))
    )


def task(project, title="Design", **fields):
    return services.save_task(Task(project=project, title=title, **fields))


# --- services -------------------------------------------------------------------


def test_project_dates_must_be_in_order(customer):
    today = timezone.localdate()
    with pytest.raises(services.ProjectError, match="deadline is before"):
        services.save_project(
            Project(name="X", start_date=today, due_date=today - timedelta(days=1))
        )


def test_tasks_get_positions_and_done_time(site):
    first, second = task(site), task(site, "Build")
    assert (first.position, second.position) == (1, 2)
    services.move_task(first, Task.Status.DONE)
    assert first.completed_at is not None
    services.move_task(first, Task.Status.DOING)
    assert first.completed_at is None
    with pytest.raises(services.ProjectError):
        services.move_task(first, "lost")


def test_board_has_a_column_per_status(site, asha):
    task(site, "Mine", assignee=asha)
    task(site, "Someone else's")
    columns = services.board()
    assert [c["status"] for c in columns] == ["todo", "doing", "waiting", "done"]
    assert len(columns[0]["tasks"]) == 2
    assert [t.title for t in services.board(assignee=asha)[0]["tasks"]] == ["Mine"]


def test_log_time_checks_hours_and_task(site, customer, asha):
    with pytest.raises(services.ProjectError, match="hours"):
        services.log_time(user=asha, project=site, hours=0)
    other = services.save_project(Project(name="Other"))
    with pytest.raises(services.ProjectError, match="another project"):
        services.log_time(user=asha, project=site, hours=1, task=task(other))
    entry = services.log_time(user=asha, project=site, hours="1.333")
    assert entry.hours == D("1.33")


def test_timer_runs_once_and_logs_minutes(site, asha):
    entry = services.start_timer(user=asha, project=site)
    assert services.running_timer(asha) == entry
    with pytest.raises(services.ProjectError, match="already running"):
        services.start_timer(user=asha, project=site)
    TimeEntry.objects.filter(pk=entry.pk).update(
        started_at=timezone.now() - timedelta(minutes=89, seconds=10)
    )
    stopped = services.stop_timer(asha)
    assert stopped.hours == D("1.50") and stopped.started_at is None
    assert services.running_timer(asha) is None
    with pytest.raises(services.ProjectError, match="No timer"):
        services.stop_timer(asha)


def test_running_timer_is_not_counted_as_time(site, asha):
    services.start_timer(user=asha, project=site)
    assert services.summary(site)["hours"] == 0
    assert services.timesheet(asha, services.week_start())["total"] == 0


def test_timesheet_adds_up_a_week(site, asha):
    start = services.week_start()
    services.log_time(user=asha, project=site, hours=2, date=start)
    services.log_time(user=asha, project=site, hours="1.5", date=start)
    services.log_time(user=asha, project=site, hours=3, date=start + timedelta(days=2))
    services.log_time(user=asha, project=site, hours=9, date=start - timedelta(days=1))
    sheet = services.timesheet(asha, start)
    assert sheet["rows"][0]["hours"][:3] == [D("3.5"), 0, D("3")]
    assert sheet["total"] == D("6.5") and len(sheet["entries"]) == 3


def test_summary(site, asha):
    site.budget_hours = D("10")
    site.save()
    done = task(site)
    services.move_task(done, Task.Status.DONE)
    task(site, "Late", due_date=timezone.localdate() - timedelta(days=1))
    services.log_time(user=asha, project=site, hours=4)
    services.log_time(user=asha, project=site, hours=1, billable=False)
    numbers = services.summary(site)
    assert numbers["tasks"] == 2 and numbers["done"] == 1 and numbers["overdue"] == 1
    assert numbers["progress"] == 50 and numbers["budget_used"] == 50
    assert numbers["unbilled"] == D("4") and numbers["unbilled_value"] == D("320.00")


def test_invoice_time_makes_a_draft_invoice(site, asha):
    from modules.orders import services as orders

    design = task(site, "Design")
    services.log_time(user=asha, project=site, hours=2, task=design)
    services.log_time(user=asha, project=site, hours="1.5", task=design)
    services.log_time(user=asha, project=site, hours=1)
    services.log_time(user=asha, project=site, hours=5, billable=False)
    made = services.invoice_time(site, user=asha)
    invoice = orders.get_document(made["id"])
    assert invoice.kind == "invoice" and invoice.status == "draft"
    assert invoice.contact_name == "Acme Traders" and invoice.reference == "WEB"
    lines = [(line.description, line.quantity, line.unit_price) for line in invoice.lines.all()]
    assert lines == [
        ("New website: Design", D("3.5"), D("80")),
        ("New website: other work", D("1"), D("80")),
    ]
    assert not services.unbilled(site).exists()
    entry = TimeEntry.objects.filter(invoice_id=invoice.pk).first()
    assert entry.invoice_label == made["label"]
    with pytest.raises(services.ProjectError, match="on an invoice"):
        services.update_entry(entry)
    with pytest.raises(services.ProjectError, match="on an invoice"):
        services.delete_entry(entry)
    with pytest.raises(services.ProjectError, match="no unbilled"):
        services.invoice_time(site)
    assert AuditEntry.objects.filter(object_type="projects.timeentry", action="update").count() == 3


def test_invoice_time_needs_orders_customer_and_rate(site, asha):
    services.log_time(user=asha, project=site, hours=1)
    site.hourly_rate = None
    site.save()
    with pytest.raises(services.ProjectError, match="hourly rate"):
        services.invoice_time(site)
    site.contact = None
    site.save()
    with pytest.raises(services.ProjectError, match="customer"):
        services.invoice_time(site)
    disable("orders")
    with pytest.raises(services.ProjectError, match="Switch on Orders"):
        services.invoice_time(site)


def test_project_with_time_cant_be_deleted(site, asha):
    services.log_time(user=asha, project=site, hours=1)
    with pytest.raises(services.ProjectError, match="time logged"):
        services.delete_project(site)
    empty = services.save_project(Project(name="Empty"))
    services.delete_project(empty)
    assert not Project.objects.filter(pk=empty.pk).exists()


# --- pages ---------------------------------------------------------------------


def signed_in(client, role):
    user = User.objects.create_user(f"user-{role.name.lower()}")
    assign_role(user, role)
    client.force_login(user)
    return user


def test_staff_can_see_projects_but_not_manage_them(client, site):
    signed_in(client, Role.STAFF)
    assert b"New website" in client.get("/projects/").content
    assert client.get(site.get_absolute_url()).status_code == 200
    assert client.get("/projects/new/").status_code == 403
    assert client.get(f"/projects/{site.pk}/invoice/").status_code == 403


def test_manager_creates_a_project_and_a_task(client, customer):
    signed_in(client, Role.MANAGER)
    response = client.post(
        "/projects/new/",
        {"name": "Shop fit-out", "code": "FIT", "contact": customer.pk, "status": "active"},
    )
    project = Project.objects.get(code="FIT")
    assert response["Location"] == project.get_absolute_url()
    response = client.post(
        "/projects/tasks/new/",
        {"project": project.pk, "title": "Measure", "status": "todo", "priority": "high"},
    )
    assert response["Location"] == project.get_absolute_url()
    page = client.get(project.get_absolute_url()).content.decode()
    assert "Measure" in page and "High priority" in page


def test_moving_a_task_on_the_board(client, site):
    signed_in(client, Role.STAFF)
    item = task(site)
    response = client.post(
        f"/projects/tasks/{item.pk}/move/", {"status": "doing"}, HTTP_HX_REQUEST="true"
    )
    item.refresh_from_db()
    assert item.status == "doing"
    assert b'<option value="doing" selected>' in response.content


def test_timer_and_timesheet_pages(client, site):
    user = signed_in(client, Role.STAFF)
    client.post("/projects/timer/start/", {"project": site.pk, "note": "Layout"})
    assert services.running_timer(user).note == "Layout"
    assert b"Timer running" in client.get("/projects/time/").content
    client.post("/projects/timer/stop/")
    assert services.running_timer(user) is None
    response = client.post(
        "/projects/time/new/",
        {
            "project": site.pk,
            "date": timezone.localdate().isoformat(),
            "hours": "2",
            "billable": "on",
        },
    )
    assert response.status_code == 302
    sheet = client.get("/projects/time/").content.decode()
    assert "New website" in sheet and "Edit" in sheet


def test_people_cant_change_each_others_time(client, site, asha):
    entry = services.log_time(user=asha, project=site, hours=1)
    signed_in(client, Role.STAFF)
    assert client.get(f"/projects/time/{entry.pk}/").status_code == 404
    client.post(f"/projects/time/{entry.pk}/delete/")
    assert TimeEntry.objects.filter(pk=entry.pk).exists()


def test_invoice_page_makes_the_invoice(client, site, asha):
    services.log_time(user=asha, project=site, hours=2)
    signed_in(client, Role.MANAGER)
    page = client.get(f"/projects/{site.pk}/invoice/").content.decode()
    assert "New website: other work" in page and "€160.00" in page
    response = client.post(f"/projects/{site.pk}/invoice/")
    assert response.status_code == 302 and response["Location"].startswith("/orders/")
    assert not services.unbilled(site).exists()


def test_dashboard_shows_projects(client, site):
    user = signed_in(client, Role.STAFF)
    task(site, "Write copy", assignee=user)
    content = client.get("/dashboard/panels/").content.decode()
    assert "Active projects" in content and "Write copy" in content
