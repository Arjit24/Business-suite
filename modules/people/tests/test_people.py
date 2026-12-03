import io
from datetime import timedelta

import pytest
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import User
from core.modules import enable
from core.roles import Role, assign_role
from modules.people import services
from modules.people.models import Department, Document, Employee

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def module_on(tmp_path):
    enable("people")
    with override_settings(MEDIA_ROOT=tmp_path):
        yield


def person(name, role):
    user = User.objects.create_user(name)
    assign_role(user, role)
    return User.objects.get(pk=user.pk)


def png(name="id.png"):
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), "white").save(buffer, "PNG")
    return SimpleUploadedFile(name, buffer.getvalue(), content_type="image/png")


@pytest.fixture
def asha():
    """Asha signs in as Staff and has a staff record with private details."""
    user = person("asha", Role.STAFF)
    shop = Department.objects.create(name="Shop floor")
    return Employee.objects.create(
        name="Asha Rao",
        job_title="Barista",
        department=shop,
        work_email="asha@teahouse.example",
        personal_phone="98765 43210",
        notes="Prefers mornings",
        user=user,
    )


def test_directory_shows_work_details_only(client, asha):
    client.force_login(person("ravi", Role.STAFF))
    page = client.get(reverse("people:index"))
    assert b"Asha Rao" in page.content and b"asha@teahouse.example" in page.content
    detail = client.get(asha.get_absolute_url()).content
    assert b"Barista" in detail
    assert b"98765" not in detail and b"Prefers mornings" not in detail
    assert client.get(reverse("people:create")).status_code == 403


def test_people_see_their_own_private_details(client, asha):
    client.force_login(asha.user)
    detail = client.get(reverse("people:me"), follow=True).content
    assert b"98765 43210" in detail
    assert b"Prefers mornings" not in detail  # notes are for Managers


def test_me_without_a_record(client):
    client.force_login(person("ravi", Role.STAFF))
    response = client.get(reverse("people:me"), follow=True)
    assert b"isn&#x27;t linked" in response.content or b"isn't linked" in response.content


def test_former_staff_are_only_for_managers(client, asha):
    asha.ends_on = timezone.localdate() - timedelta(days=1)
    asha.save()
    client.force_login(person("ravi", Role.STAFF))
    assert b"Asha Rao" not in client.get(reverse("people:index")).content
    assert client.get(asha.get_absolute_url()).status_code == 404
    client.force_login(person("meera", Role.MANAGER))
    assert b"Asha Rao" in client.get(reverse("people:index"), {"former": "1"}).content
    assert client.get(asha.get_absolute_url()).status_code == 200


def test_manager_adds_and_edits_staff(client, asha):
    client.force_login(person("meera", Role.MANAGER))
    response = client.post(
        reverse("people:create"),
        {"name": "Ravi Kumar", "job_title": "Cook", "manager": asha.pk, "employment": "part_time"},
    )
    ravi = Employee.objects.get(name="Ravi Kumar")
    assert response["Location"] == ravi.get_absolute_url()
    assert ravi.manager == asha
    assert b"Ravi Kumar" in client.get(asha.get_absolute_url()).content  # in Asha's team
    csv = client.get(reverse("people:export"))
    assert b"Ravi Kumar" in b"".join(csv.streaming_content if csv.streaming else [csv.content])


def test_nobody_reports_to_themselves(asha):
    ravi = Employee.objects.create(name="Ravi", manager=asha)
    asha.manager = ravi
    with pytest.raises(services.PeopleError):
        services.save_employee(asha)


def test_an_account_links_to_one_record(asha):
    from modules.people.forms import EmployeeForm

    form = EmployeeForm()
    assert asha.user not in form.fields["user"].queryset
    assert asha.user in EmployeeForm(instance=asha).fields["user"].queryset


def test_documents_are_checked_and_private(client, asha):
    manager = person("meera", Role.MANAGER)
    client.force_login(manager)
    url = reverse("people:document_add", args=[asha.pk])
    fake = SimpleUploadedFile("id.pdf", b"not really a pdf", content_type="application/pdf")
    client.post(url, {"title": "Passport", "kind": "identity", "file": fake})
    assert not Document.objects.exists()
    soon = timezone.localdate() + timedelta(days=10)
    client.post(url, {"title": "Passport", "kind": "identity", "file": png(), "expires_on": soon})
    document = Document.objects.get()
    file_url = reverse("people:document", args=[document.pk])
    assert client.get(file_url).status_code == 200
    assert services.summary()["expiring"] == 1
    client.force_login(asha.user)
    assert client.get(file_url).status_code == 200  # her own
    client.force_login(person("ravi", Role.STAFF))
    assert client.get(file_url).status_code == 404
    client.force_login(manager)
    stored = document.file.name
    client.post(reverse("people:document_delete", args=[document.pk]))
    assert not Document.objects.exists()
    assert not default_storage.exists(stored)


def test_departments(client, asha):
    client.force_login(person("meera", Role.MANAGER))
    client.post(reverse("people:departments"), {"name": "Kitchen"})
    assert Department.objects.filter(name="Kitchen").exists()
    shop = Department.objects.get(name="Shop floor")
    client.post(reverse("people:department_delete", args=[shop.pk]))
    asha.refresh_from_db()
    assert asha.department is None


def test_dashboard_tile_for_managers(client, asha):
    client.force_login(person("meera", Role.MANAGER))
    assert b"Staff" in client.get(reverse("dashboard_panels")).content


def test_report_ids_and_manager_user(asha):
    ravi = Employee.objects.create(name="Ravi", manager=asha)
    assert services.report_ids(asha.user) == [ravi.pk]
    assert services.manager_user(ravi.pk) == asha.user
    assert services.manager_user(asha.pk) is None
