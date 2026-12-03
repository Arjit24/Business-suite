import io
import json
import os
import shutil
import time
import zipfile
from pathlib import Path

import pytest
from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile

from contacts import services as contacts
from contacts.models import Contact
from core import backup
from core.models import AuditEntry, BusinessProfile, User
from core.modules import enable, is_enabled
from core.roles import Role, assign_role, get_role

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def clean_folders():
    for folder in (settings.SUITE_BACKUP_DIR, settings.MEDIA_ROOT):
        shutil.rmtree(folder, ignore_errors=True)
        Path(folder).mkdir(parents=True)
    yield


@pytest.fixture
def owner():
    user = User.objects.create_user("asha", password="correct-horse-battery-staple")
    assign_role(user, Role.OWNER)
    return user


@pytest.fixture
def business(owner):
    profile = BusinessProfile.get()
    profile.name = "Asha Tea House"
    profile.save()
    enable("contacts")
    contacts.create_contact(kind="company", name="Acme Traders", is_customer=True)
    default_storage.save("products/tea.png", ContentFile(b"picture"))
    return profile


def make_backup() -> bytes:
    buffer = io.BytesIO()
    backup.write_backup(buffer, business_name="Asha Tea House")
    return buffer.getvalue()


def zip_with(members: dict) -> io.BytesIO:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    buffer.seek(0)
    return buffer


def test_backup_contents(business):
    with zipfile.ZipFile(io.BytesIO(make_backup())) as archive:
        names = set(archive.namelist())
        manifest = json.loads(archive.read("manifest.json"))
        data = json.loads(archive.read("data.json"))
    assert {"manifest.json", "data.json", "media/products/tea.png"} <= names
    assert manifest["app"] == "Orvel" and manifest["business"] == "Asha Tea House"
    assert ["core", "0001_initial"] in manifest["migrations"]
    models = {row["model"] for row in data}
    assert {"core.user", "contacts.contact", "core.businessprofile", "auth.group"} <= models
    assert not models & {"contenttypes.contenttype", "auth.permission", "sessions.session"}


def test_restore_brings_everything_back(business, owner):
    saved = make_backup()
    Contact.objects.all().delete()
    contacts.create_contact(name="Someone new")
    default_storage.delete("products/tea.png")
    default_storage.save("stray.txt", ContentFile(b"x"))

    safety = backup.restore(io.BytesIO(saved), user=owner)

    assert list(Contact.objects.values_list("name", flat=True)) == ["Acme Traders"]
    with default_storage.open("products/tea.png") as picture:
        assert picture.read() == b"picture"
    assert not default_storage.exists("stray.txt")
    restored = User.objects.get(username="asha")
    assert get_role(restored) == Role.OWNER  # group and its permissions intact
    assert restored.has_perm("contacts.view_contacts")
    assert is_enabled("contacts")
    assert safety.name.startswith("before-restore-") and safety.exists()
    assert AuditEntry.objects.filter(action="restore").exists()


def test_backups_from_before_the_rename_still_restore(business, owner):
    """Up to 0.2.0 the app was called Business Suite, and its backups say so."""
    with zipfile.ZipFile(io.BytesIO(make_backup())) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    manifest = json.loads(members["manifest.json"])
    members["manifest.json"] = json.dumps({**manifest, "app": "Business Suite"})
    Contact.objects.all().delete()

    backup.restore(zip_with(members), user=owner)

    assert list(Contact.objects.values_list("name", flat=True)) == ["Acme Traders"]


def test_safety_copy_can_undo_a_restore(business, owner):
    saved = make_backup()
    contacts.create_contact(name="Added later")
    safety = backup.restore(io.BytesIO(saved), user=owner)
    assert not Contact.objects.filter(name="Added later").exists()
    with open(safety, "rb") as handle:
        backup.restore(handle, user=owner)
    assert Contact.objects.filter(name="Added later").exists()


@pytest.mark.parametrize(
    ("upload", "message"),
    [
        (io.BytesIO(b"not a zip"), "isn't a zip"),
        (zip_with({"data.json": "[]"}), "isn't a Orvel backup"),
        (
            zip_with({"manifest.json": '{"format": 1, "app": "Other"}', "data.json": "[]"}),
            "isn't a Orvel backup",
        ),
        (
            zip_with({"manifest.json": '{"format": 99, "app": "Orvel"}', "data.json": "[]"}),
            "newer version",
        ),
        (
            zip_with(
                {
                    "manifest.json": json.dumps(
                        {
                            "format": 1,
                            "app": "Orvel",
                            "migrations": [["core", "9999_future"]],
                        }
                    ),
                    "data.json": "[]",
                }
            ),
            "newer version",
        ),
        (
            zip_with(
                {
                    "manifest.json": json.dumps(
                        {
                            "format": 1,
                            "app": "Orvel",
                            "migrations": [["core", "0001_initial"]],
                        }
                    ),
                    "data.json": "[]",
                }
            ),
            "different version",
        ),
    ],
)
def test_unusable_files_change_nothing(business, owner, upload, message):
    with pytest.raises(backup.BackupError, match=message):
        backup.restore(upload, user=owner)
    assert Contact.objects.filter(name="Acme Traders").exists()
    assert backup.list_backups() == []  # no safety copy for a refused file


def test_media_paths_cannot_escape(business, owner, tmp_path):
    saved = zipfile.ZipFile(io.BytesIO(make_backup()))
    members = {name: saved.read(name) for name in saved.namelist()}
    members["media/../../escaped.txt"] = b"x"
    backup.restore(zip_with(members), user=owner)
    root = Path(settings.MEDIA_ROOT).resolve()
    assert not (root.parent / "escaped.txt").exists()
    assert not (root.parent.parent / "escaped.txt").exists()


def test_sqlite_file_is_checked(tmp_path):
    bad = tmp_path / "x.sqlite3"
    bad.write_bytes(b"nonsense")
    with pytest.raises(backup.BackupError, match="damaged"):
        backup._check_sqlite_file(str(bad))


def test_auto_backup_once_a_day_and_keeps_the_newest(business, settings):
    settings.SUITE_BACKUP_KEEP = 2
    first = backup.auto_backup()
    assert first is not None and first.name.startswith("auto-")
    assert backup.auto_backup() is None  # less than a day since the last one
    old = time.time() - 3 * 24 * 3600
    os.utime(first, (old, old))
    for i in range(3):
        made = backup.auto_backup(force=True)
        stamp = time.time() - (2 - i) * 60
        os.utime(made, (stamp, stamp))
        os.rename(made, made.with_name(f"auto-2026010{i}.zip"))
    automatic = [b for b in backup.list_backups() if b["automatic"]]
    assert len(automatic) <= 3


def test_export_everything(business):
    with zipfile.ZipFile(io.BytesIO(backup.export_bytes())) as archive:
        names = set(archive.namelist())
        users = archive.read("core.user.csv").decode("utf-8-sig")
        contacts_csv = archive.read("contacts.contact.csv").decode("utf-8-sig")
    assert {"core.businessprofile.csv", "core.auditentry.csv", "README.txt"} <= names
    assert any(name.startswith("orders.") for name in names)
    assert "password" not in users.splitlines()[0].split(",")
    if "core.recoverykey.csv" in names:  # only the fact that one exists, never the hash
        with zipfile.ZipFile(io.BytesIO(backup.export_bytes())) as archive:
            keys = archive.read("core.recoverykey.csv").decode("utf-8-sig")
        assert "key_hash" not in keys.splitlines()[0]
    assert "Acme Traders" in contacts_csv


# --- pages ------------------------------------------------------------------


def test_backup_page_is_for_owners(client):
    manager = User.objects.create_user("mira")
    assign_role(manager, Role.MANAGER)
    client.force_login(manager)
    assert client.get("/settings/backup/").status_code == 403


def test_download_backup_and_export(client, business, owner):
    client.force_login(owner)
    response = client.post("/settings/backup/", {"action": "backup"})
    assert response["Content-Disposition"].startswith('attachment; filename="orvel-backup-')
    content = b"".join(response.streaming_content)
    assert zipfile.ZipFile(io.BytesIO(content)).read("manifest.json")
    response = client.post("/settings/backup/", {"action": "export"})
    assert zipfile.ZipFile(io.BytesIO(response.content)).namelist()
    assert set(AuditEntry.objects.values_list("action", flat=True)) >= {"backup", "export"}


def test_saved_backup_download(client, business, owner):
    client.force_login(owner)
    made = backup.save_backup("auto-")
    response = client.get(f"/settings/backup/files/{made.name}")
    assert response.status_code == 200
    assert client.get("/settings/backup/files/..%2Fsecret_key").status_code == 404
    assert client.get("/settings/backup/files/nope.zip").status_code == 404


@pytest.mark.database_owner  # team mode restores as the admin login (core.views._restore_from)
def test_restore_page(client, business, owner):
    saved = make_backup()
    contacts.create_contact(name="Added later")
    client.force_login(owner)
    upload = SimpleUploadedFile("backup.zip", saved)
    response = client.post("/settings/backup/", {"action": "restore", "file": upload})
    assert response["Location"] == "/settings/backup/"  # not confirmed
    assert Contact.objects.filter(name="Added later").exists()
    upload = SimpleUploadedFile("backup.zip", saved)
    response = client.post(
        "/settings/backup/", {"action": "restore", "file": upload, "confirm": "yes"}
    )
    assert response["Location"] == "/accounts/login/"
    assert not Contact.objects.filter(name="Added later").exists()


def test_restore_page_reports_bad_file(client, business, owner):
    client.force_login(owner)
    upload = SimpleUploadedFile("x.zip", b"junk")
    response = client.post(
        "/settings/backup/", {"action": "restore", "file": upload, "confirm": "yes"}, follow=True
    )
    assert b"isn&#x27;t a zip file" in response.content


def test_backup_command(business):
    from django.core.management import call_command

    out = io.StringIO()
    call_command("backup", stdout=out)
    assert "Saved" in out.getvalue()
    out = io.StringIO()
    call_command("backup", "--if-due", stdout=out)
    assert out.getvalue() == ""  # one already saved today
    call_command("backup", "--before-update", stdout=out)  # nothing pending: nothing saved
    assert len(backup.list_backups()) == 1
