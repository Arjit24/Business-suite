"""Uploads kept in the database (team mode) or the media folder (core.storage)."""

import hashlib
import io
import json
import zipfile

import pytest
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.core.management.base import CommandError
from django.urls import reverse

from core import backup, storage
from core.models import AuditEntry, User
from core.roles import Role, assign_role
from filestore.models import StoredFile

pytestmark = pytest.mark.django_db

MOVED = "Moved files from this computer into the database"


@pytest.fixture(autouse=True)
def fresh_folders(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path / "media"
    settings.SUITE_FILE_CACHE_DIR = tmp_path / "cache"
    settings.SUITE_BACKUP_DIR = tmp_path / "backups"
    settings.SUITE_FILE_STORAGE = "database"
    return settings


def local(settings, name, data):
    path = settings.MEDIA_ROOT / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def read(name):
    with default_storage.open(name) as handle:
        return handle.read()


def person(name, role):
    user = User.objects.create_user(name)
    assign_role(user, role)
    return user


def test_auto_means_the_database_on_postgres_only(settings):
    from django.db import connection

    settings.SUITE_FILE_STORAGE = "auto"
    assert storage.in_database() == (connection.vendor == "postgresql")


def test_saved_in_the_database(settings):
    name = default_storage.save("products/a.png", ContentFile(b"abc"))
    assert name == "products/a.png"
    row = StoredFile.objects.get(name=name)
    assert (row.size, row.content_type) == (3, "image/png")
    assert row.sha256 == hashlib.sha256(b"abc").hexdigest()
    assert not settings.MEDIA_ROOT.exists() or not any(settings.MEDIA_ROOT.rglob("*.png"))
    assert read(name) == b"abc"
    assert default_storage.exists(name) and default_storage.size(name) == 3
    assert default_storage.listdir("products") == ([], ["a.png"])
    # The same name again gets a new name rather than replacing the file.
    assert default_storage.save("products/a.png", ContentFile(b"def")) != name


def test_read_cache_by_sha256():
    name = default_storage.save("products/a.png", ContentFile(b"abc"))
    sha = hashlib.sha256(b"abc").hexdigest()
    cached = storage.file_cache_dir() / sha[:2] / sha
    assert cached.read_bytes() == b"abc"
    cached.unlink()
    assert read(name) == b"abc"
    assert cached.exists()
    cached.write_bytes(b"short")  # wrong size: not trusted
    assert read(name) == b"abc"
    storage.clear_cache()
    assert storage.cache_size() == 0


def test_cache_is_pruned(settings):
    settings.SUITE_FILE_CACHE_MAX_BYTES = 10
    for n in range(5):
        default_storage.save(f"products/{n}.png", ContentFile(bytes([n]) * 4))
    assert storage.cache_size() <= 10


def test_audited_without_the_bytes():
    name = default_storage.save("products/a.png", ContentFile(b"abc"))
    created = AuditEntry.objects.get(object_type="filestore.storedfile", action="create")
    assert "data" not in created.changes and created.changes["name"] == [None, name]
    default_storage.delete(name)
    assert not StoredFile.objects.exists()
    assert AuditEntry.objects.filter(object_type="filestore.storedfile", action="delete").exists()


@pytest.mark.parametrize("mode", ["disk", "database"])
def test_nothing_over_10_mb(settings, mode):
    settings.SUITE_FILE_STORAGE = mode
    with pytest.raises(storage.FileTooLarge):
        default_storage.save("expenses/big.pdf", ContentFile(b"x" * (storage.MAX_BYTES + 1)))
    assert storage.all_files() == []


def test_disk_mode_uses_the_media_folder(settings):
    settings.SUITE_FILE_STORAGE = "disk"
    name = default_storage.save("products/a.png", ContentFile(b"abc"))
    assert (settings.MEDIA_ROOT / name).read_bytes() == b"abc"
    assert not StoredFile.objects.exists()
    assert storage.all_files() == [name]


def test_older_local_files_are_found_then_moved(settings):
    path = local(settings, "products/old.png", b"old")
    assert read("products/old.png") == b"old"
    assert storage.all_files() == ["products/old.png"]

    out = io.StringIO()
    call_command("move_files_to_database", stdout=out)

    assert "Moved 1 file" in out.getvalue()
    assert StoredFile.objects.filter(name="products/old.png").exists()
    assert not path.exists()
    assert read("products/old.png") == b"old"
    assert AuditEntry.objects.filter(object_label=MOVED).count() == 1


def test_move_keeps_a_different_local_copy(settings):
    default_storage.save("products/a.png", ContentFile(b"in the database"))
    path = local(settings, "products/a.png", b"different")
    result = storage.move_local_files_to_database()
    assert result["already"] == ["products/a.png"] and path.exists()
    assert read("products/a.png") == b"in the database"


def test_move_needs_database_mode(settings):
    settings.SUITE_FILE_STORAGE = "disk"
    with pytest.raises(CommandError):
        call_command("move_files_to_database")


@pytest.mark.parametrize("mode", ["disk", "database"])
def test_backup_and_restore_carry_the_files(settings, mode):
    settings.SUITE_FILE_STORAGE = mode
    default_storage.save("expenses/r.pdf", ContentFile(b"%PDF-1 receipt"))
    saved = io.BytesIO()
    backup.write_backup(saved)
    with zipfile.ZipFile(io.BytesIO(saved.getvalue())) as archive:
        assert archive.read("media/expenses/r.pdf") == b"%PDF-1 receipt"
        rows = json.loads(archive.read("data.json"))
    assert not [row for row in rows if row["model"] == "filestore.storedfile"]

    default_storage.delete("expenses/r.pdf")
    default_storage.save("stray.txt", ContentFile(b"x"))
    backup.restore(io.BytesIO(saved.getvalue()))

    assert read("expenses/r.pdf") == b"%PDF-1 receipt"
    assert not default_storage.exists("stray.txt")


def test_restore_ignores_names_outside_the_store():
    members = [("../escape.txt", io.BytesIO(b"x")), ("/abs.txt", io.BytesIO(b"x"))]
    members.append(("products/ok.png", io.BytesIO(b"ok")))
    assert storage.replace_all(members) == 1
    assert storage.all_files() == ["products/ok.png"]


def test_files_page_for_owners_only(client):
    default_storage.save("products/a.png", ContentFile(b"abc"))
    client.force_login(person("ravi", Role.STAFF))
    assert client.get(reverse("files")).status_code == 403
    client.force_login(person("owner", Role.OWNER))
    response = client.get(reverse("files"))
    assert response.status_code == 200
    assert b"Product pictures" in response.content


def test_owner_moves_files_from_the_page(client, settings):
    local(settings, "people/2026/01/id.pdf", b"%PDF")
    client.force_login(person("owner", Role.OWNER))
    assert b"Move them into the database" in client.get(reverse("files")).content
    response = client.post(reverse("files"), {"action": "move"})
    assert response.status_code == 302
    assert StoredFile.objects.filter(name="people/2026/01/id.pdf").exists()


def test_media_serves_product_pictures_only(client):
    default_storage.save("products/a.png", ContentFile(b"abc"))
    default_storage.save("expenses/r.pdf", ContentFile(b"%PDF"))
    client.force_login(person("ravi", Role.STAFF))
    response = client.get(reverse("media", args=["products/a.png"]))
    assert response.status_code == 200
    assert b"".join(response.streaming_content) == b"abc"
    assert response["X-Content-Type-Options"] == "nosniff"
    assert client.get(reverse("media", args=["expenses/r.pdf"])).status_code == 404
    assert client.get(reverse("media", args=["products/missing.png"])).status_code == 404
    client.logout()
    assert client.get(reverse("media", args=["products/a.png"])).status_code == 302


def test_local_copies_of_stored_files_are_not_waiting_to_move(settings):
    """After moving into team mode this computer keeps its own copies, for
    when team mode is switched off; they aren't offered for moving again."""
    default_storage.save("products/a.png", ContentFile(b"abc"))
    path = local(settings, "products/a.png", b"abc")
    local(settings, "products/new.png", b"new")
    assert storage.local_files() == ["products/new.png"]
    storage.move_local_files_to_database()
    assert path.exists() and storage.local_files() == []


def test_add_files_to_another_database_alias():
    count = storage.add_files(
        [("expenses/r.pdf", io.BytesIO(b"%PDF")), ("../x", io.BytesIO(b"x"))], using="default"
    )
    assert count == 1 and read("expenses/r.pdf") == b"%PDF"
