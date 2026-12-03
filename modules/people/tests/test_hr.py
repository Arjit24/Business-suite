"""Encrypted HR data (modules.people.hr): unreadable without a seal, readable
by the right people, seals that follow roles and passwords, and nothing lost
on a reset or a recovery."""

import io
import json
import re
from types import SimpleNamespace

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, RequestFactory, override_settings
from django.urls import reverse

from core import accounts, testing, user_keys
from core.models import User, UserKey
from core.modules import enable
from core.roles import Role, assign_role
from modules.people import hr, services
from modules.people.models import Document, Employee, HRKey, PrivateRecord, Seal

pytestmark = pytest.mark.django_db

PASSWORD = "a-Long-test-password-1"
PHONE = "98765 43210"


@pytest.fixture(autouse=True)
def module_on(tmp_path):
    enable("people")
    user_keys.forget_all()
    with override_settings(MEDIA_ROOT=tmp_path):
        yield


def person(name, role):
    user = User.objects.create_user(name, password=PASSWORD)
    assign_role(user, role)
    return User.objects.get(pk=user.pk)


def sign_in(user, password=PASSWORD, client=None):
    client = client or Client()
    client.force_login(User.objects.get(pk=user.pk))
    testing.unlock_keys(client, user, password)
    return client


def held(client):
    return user_keys._find(client.session[user_keys.SESSION_KEY])


def details(employee, user, keys) -> dict | None:
    with user_keys.using(keys):
        return services.private_details(employee, User.objects.get(pk=user.pk))


def hr_holders() -> set:
    return {s.user_key.user.username for s in Seal.objects.filter(employee=None)}


@pytest.fixture
def olga():
    return person("olga", Role.OWNER)


@pytest.fixture
def team(olga):
    """Olga (Owner) signed in; Meera (Manager) and Sam (Staff, with a record
    holding private details) have signed in once too."""
    meera, sam = person("meera", Role.MANAGER), person("sam", Role.STAFF)
    clients = {"meera": sign_in(meera), "sam": sign_in(sam)}
    clients["olga"] = sign_in(olga)  # makes the HR key, shares it with Meera
    record = Employee.objects.create(name="Sam Lee", user=sam)
    with user_keys.using(held(clients["olga"])):
        services.save_private(record, {"personal_phone": PHONE, "notes": "Late twice"})
    return SimpleNamespace(olga=olga, meera=meera, sam=sam, record=record, clients=clients)


def test_the_first_owner_to_sign_in_makes_the_hr_key(olga):
    assert not hr.exists()
    sign_in(olga)
    assert hr.exists() and hr_holders() == {"olga"}
    sign_in(person("oscar", Role.OWNER))  # no second key, and he can't open it yet
    assert HRKey.objects.count() == 1 and hr_holders() == {"olga"}


def test_people_switched_on_after_the_owner_signed_in(olga):
    from core.modules import disable

    disable("people")
    client = sign_in(olga)  # no HR key: People was off
    assert not hr.exists()
    enable("people")
    sam = Employee.objects.create(name="Sam Lee")
    with user_keys.using(held(client)):
        services.save_private(sam, {"personal_phone": PHONE})
    assert hr.exists() and PrivateRecord.objects.get(employee=sam).details


def test_nothing_private_is_stored_in_the_clear(team):
    record = PrivateRecord.objects.get(employee=team.record)
    stored = json.dumps(list(PrivateRecord.objects.values()), default=str)
    stored += json.dumps(list(Seal.objects.values()), default=str)
    assert PHONE not in stored and "Late twice" not in stored
    assert record.waiting is None and not record.waiting_notes
    assert "Late twice" not in str(list(team.record.__class__.objects.values()))


def test_readable_by_the_right_people_only(team):
    olga = details(team.record, team.olga, held(team.clients["olga"]))
    assert olga["personal_phone"] == PHONE and olga["notes"] == "Late twice"
    meera = details(team.record, team.meera, held(team.clients["meera"]))
    assert meera["personal_phone"] == PHONE and meera["notes"] == "Late twice"
    sam = details(team.record, team.sam, held(team.clients["sam"]))
    assert sam["personal_phone"] == PHONE and sam["notes"] == ""  # never the notes
    # Another member of staff has a key, but nothing is sealed to it.
    priya = person("priya", Role.STAFF)
    assert details(team.record, priya, held(sign_in(priya))) is None
    # Without keys open (Orvel restarted), nobody reads it.
    assert details(team.record, team.olga, None) is None


def test_pages_say_when_details_are_locked(team, client):
    sam_page = team.clients["sam"].get(team.record.get_absolute_url()).content
    assert PHONE.encode() in sam_page
    user_keys.forget_all()  # Orvel restarted; the session lives on
    client.force_login(team.sam)
    page = client.get(team.record.get_absolute_url()).content
    assert PHONE.encode() not in page and b"type your password again" in page
    assert reverse("unlock").encode() in page
    client.post(reverse("unlock"), {"password": PASSWORD})
    assert PHONE.encode() in client.get(team.record.get_absolute_url()).content


def test_a_locked_manager_cant_overwrite_details(team):
    tom = person("tom", Role.MANAGER)
    client = sign_in(tom)  # nobody holding the HR key has signed in since
    form = client.get(reverse("people:edit", args=[team.record.pk])).content
    assert b"open for you once" in form and b'name="personal_phone"' not in form
    client.post(
        reverse("people:edit", args=[team.record.pk]),
        {"name": "Sam Lee", "employment": "full_time"},
    )
    assert details(team.record, team.olga, held(team.clients["olga"]))["personal_phone"] == PHONE
    upload = SimpleUploadedFile("id.png", _png(), content_type="image/png")
    page = client.post(
        reverse("people:document_add", args=[team.record.pk]),
        {"title": "ID", "kind": "identity", "file": upload},
        follow=True,
    )
    assert not Document.objects.exists() and b"locked for you" in page.content


def test_seals_follow_roles(team):
    olga = held(team.clients["olga"])
    with user_keys.using(olga):
        accounts.update_user(
            team.meera,
            role=Role.STAFF,
            is_active=True,
            first_name="",
            last_name="",
            email="",
            by=team.olga,
        )
    assert hr_holders() == {"olga"}
    assert details(team.record, team.meera, held(team.clients["meera"])) is None
    with user_keys.using(olga):
        accounts.update_user(
            team.sam,
            role=Role.MANAGER,
            is_active=True,
            first_name="",
            last_name="",
            email="",
            by=team.olga,
        )
    assert hr_holders() == {"olga", "sam"}
    with user_keys.using(olga):
        accounts.switch_off(User.objects.get(pk=team.sam.pk), by=team.olga)
    assert hr_holders() == {"olga"}


def test_the_last_seal_is_never_taken_away(team):
    # Meera holds it, and Olga has no key at all any more (somehow). Demoting
    # Meera with nobody else able to open it would lose everything: she keeps it.
    UserKey.objects.filter(user=team.olga).delete()
    assign_role(team.meera, Role.STAFF)
    with user_keys.using(held(team.clients["meera"])):
        hr.sync()
    assert hr_holders() == {"meera"}


def test_new_managers_get_the_key_from_the_owner_who_adds_them(team):
    with user_keys.using(held(team.clients["olga"])):
        user, password = accounts.add_user(username="nina", role=Role.MANAGER, by=team.olga)
    assert "nina" in hr_holders()
    assert details(team.record, user, held(sign_in(user, password)))["personal_phone"] == PHONE


def test_linking_a_record_seals_it_to_the_person(team):
    priya = person("priya", Role.STAFF)
    sign_in(priya)
    client = team.clients["meera"]
    client.post(
        reverse("people:edit", args=[team.record.pk]),
        {"name": "Sam Lee", "employment": "full_time", "user": priya.pk, "personal_phone": PHONE},
    )
    assert details(team.record, priya, held(sign_in(priya)))["personal_phone"] == PHONE
    assert not Seal.objects.filter(employee=team.record, user_key__user=team.sam).exists()


def test_changing_your_password_keeps_access(team):
    client = team.clients["meera"]
    client.post(
        reverse("password_change"),
        {
            "old_password": PASSWORD,
            "new_password1": "x-New-pass-0042",
            "new_password2": "x-New-pass-0042",
        },
    )
    user_keys.forget_all()
    meera = sign_in(team.meera, "x-New-pass-0042")
    assert details(team.record, team.meera, held(meera))["personal_phone"] == PHONE


def test_a_reset_by_an_owner_who_holds_the_key_moves_the_seals(team):
    with user_keys.using(held(team.clients["olga"])):
        temporary = accounts.reset_to_temporary(team.meera, by=team.olga)
        temporary_sam = accounts.reset_to_temporary(team.sam, by=team.olga)
    meera, sam = sign_in(team.meera, temporary), sign_in(team.sam, temporary_sam)
    assert details(team.record, team.meera, held(meera))["notes"] == "Late twice"
    assert details(team.record, team.sam, held(sam))["personal_phone"] == PHONE
    # The retired keys' seals are gone once the new keys have theirs.
    assert not Seal.objects.filter(user_key__retired_at__isnull=False).exists()


def test_a_reset_by_someone_who_cant_open_it_loses_nothing(team):
    oscar = person("oscar", Role.OWNER)  # never signed in: holds nothing
    temporary = accounts.reset_to_temporary(team.meera, by=oscar)
    User.objects.filter(pk=team.meera.pk).update(must_change_password=False)
    meera = sign_in(team.meera, temporary)
    assert details(team.record, team.meera, held(meera)) is None
    page = meera.get(team.record.get_absolute_url()).content
    assert b"from before it was reset" in page
    # The old password still opens what was sealed to the old key ...
    meera.post(reverse("unlock"), {"password": PASSWORD})
    assert details(team.record, team.meera, held(meera))["personal_phone"] == PHONE
    # ... and she re-sealed it to her new key as she did.
    user_keys.forget_all()
    meera = sign_in(team.meera, temporary)
    assert details(team.record, team.meera, held(meera))["personal_phone"] == PHONE


def test_an_owner_reset_by_another_owner_comes_back_with_the_recovery_key(olga):
    record = Employee.objects.create(name="Sam Lee")
    client = sign_in(olga)
    with user_keys.using(held(client)):
        services.save_private(record, {"personal_phone": PHONE})
        recovery = accounts.new_recovery_key(olga)
    oscar = person("oscar", Role.OWNER)
    accounts.reset_to_temporary(olga, by=oscar)  # Olga was the only one holding it
    user_keys.forget_all()
    assert hr_holders() == {"olga"}  # still sealed to her old (retired) key
    accounts.recover(RequestFactory().post("/"), "olga", recovery, "x-Back-again-pass-7")
    keys = held(sign_in(olga, "x-Back-again-pass-7"))
    assert details(record, olga, keys)["personal_phone"] == PHONE
    assert not Seal.objects.filter(user_key__retired_at__isnull=False).exists()


def test_details_from_before_the_update_wait_until_an_owner_signs_in(olga, tmp_path):
    """The migration moves the old columns into `waiting`; they're encrypted
    the first time an Owner signs in, documents too."""
    sam = Employee.objects.create(name="Sam Lee")
    PrivateRecord.objects.create(
        employee=sam,
        waiting={"personal_phone": PHONE, "birthday": "1990-04-02"},
        waiting_notes="Old note",
    )
    document = Document(employee=sam, title="Contract")
    document.file.save("contract.png", SimpleUploadedFile("c.png", _png()), save=False)
    document.save()
    meera = person("meera", Role.MANAGER)
    # Before: as it was, for the people who could see it.
    before = details(sam, meera, held(sign_in(meera)))
    assert before["personal_phone"] == PHONE and before["notes"] == "Old note"
    assert str(before["birthday"]) == "1990-04-02"
    sign_in(olga)
    record = PrivateRecord.objects.get(employee=sam)
    assert record.waiting is None and record.waiting_notes == "" and record.details
    document.refresh_from_db()
    assert document.sealed
    with document.file.open("rb") as stored:
        assert not stored.read().startswith(b"\x89PNG")
    keys = held(sign_in(meera))  # shared with Meera at Olga's sign-in
    after = details(sam, meera, keys)
    assert after["personal_phone"] == PHONE and after["notes"] == "Old note"
    with user_keys.using(keys):
        assert services.document_bytes(document).startswith(b"\x89PNG")


def test_the_migration_moves_private_columns_out(olga):
    import importlib

    from django.apps import apps as real_apps

    migration = importlib.import_module("modules.people.migrations.0003_encrypted_hr_data")
    sam, ravi = Employee.objects.create(name="Sam"), Employee.objects.create(name="Ravi")
    for row in (sam, ravi):  # the columns as they were before
        for name in migration.PRIVATE:
            setattr(row, name, None if name == "birthday" else "")
        row.notes = ""
    sam.personal_phone, sam.notes = PHONE, "N"

    everyone = SimpleNamespace(iterator=lambda: iter([sam, ravi]))

    class OldEmployees:
        objects = SimpleNamespace(using=lambda db: SimpleNamespace(all=lambda: everyone))

    class Apps:
        def get_model(self, app, name):
            return OldEmployees if name == "Employee" else real_apps.get_model(app, name)

    from django.db import connection

    migration.move_out(Apps(), SimpleNamespace(connection=connection))
    record = PrivateRecord.objects.get(employee=sam)
    assert record.waiting == {"personal_phone": PHONE} and record.waiting_notes == "N"
    assert not PrivateRecord.objects.filter(employee=ravi).exists()


def test_exports_leave_out_private_details(team):
    from core import backup

    archive = io.BytesIO()
    backup.write_export(archive)
    import zipfile

    with zipfile.ZipFile(archive) as files:
        text = "".join(files.read(name).decode("utf-8", "replace") for name in files.namelist())
    assert PHONE not in text and "Late twice" not in text
    for column in ("details", "record_key", "waiting", "data", "known"):
        assert not re.search(rf"(^|,){column}(,|$)", text, re.MULTILINE)


def _png():
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), "white").save(buffer, "PNG")
    return buffer.getvalue()
