"""Where uploaded files (product pictures, receipts, staff documents) are kept.

`SuiteStorage` is the default storage (the `STORAGES` setting). It hands every
call to one of two places:

- the media folder on this computer (`MEDIA_ROOT`), for a single-computer
  install on SQLite, exactly as before;
- the database (`filestore.StoredFile`), in team mode, when every install
  shares one Postgres database and a file saved on one computer must open on
  the others.

`SUITE_FILE_STORAGE` chooses: "auto" (the database on Postgres, the folder
otherwise), "disk" or "database".

Files read from the database are kept in a local cache (`file_cache_dir()`),
named by their SHA-256, so opening the same picture again doesn't fetch it
again. A name never changes its contents (uploads get fresh random names), and
the cache is checked by size, so it never shows a stale file.

In database mode, files still in the media folder from before (a server that
switched to Postgres, a computer that joined team mode) can still be opened
until `move_local_files_to_database()` (`manage.py move_files_to_database`)
moves them in.
"""

import hashlib
import mimetypes
import os
import shutil
import tempfile
from collections.abc import Iterable, Iterator
from pathlib import Path, PurePosixPath

from django.conf import settings
from django.core.files import File
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage, Storage
from django.db import connection, transaction
from django.utils.deconstruct import deconstructible

from core.uploads import MAX_BYTES

CHUNK = 64 * 1024


class FileTooLarge(ValueError):
    """An upload is over MAX_BYTES; the message is safe to show."""

    def __init__(self, name=""):
        super().__init__(f"Files must be {MAX_BYTES // (1024 * 1024)} MB or smaller.")
        self.name = name


def in_database() -> bool:
    """True when uploads are kept in the database (team mode)."""
    mode = getattr(settings, "SUITE_FILE_STORAGE", "auto")
    if mode == "auto":
        return connection.vendor == "postgresql"
    return mode == "database"


def _stored_file():
    from filestore.models import StoredFile

    return StoredFile


def _read_all(content) -> bytes:
    """The whole upload as bytes, refusing anything over MAX_BYTES."""
    if getattr(content, "size", None) is not None and content.size > MAX_BYTES:
        raise FileTooLarge(getattr(content, "name", ""))
    if hasattr(content, "seek"):
        content.seek(0)
    chunks = (
        content.chunks(CHUNK)
        if hasattr(content, "chunks")
        else iter(lambda: content.read(CHUNK), b"")
    )
    parts, total = [], 0
    for chunk in chunks:
        if isinstance(chunk, str):
            chunk = chunk.encode()
        total += len(chunk)
        if total > MAX_BYTES:
            raise FileTooLarge(getattr(content, "name", ""))
        parts.append(chunk)
    return b"".join(parts)


def _content_type(name: str, content=None) -> str:
    given = getattr(content, "content_type", None)
    if given:
        return str(given)[:100]
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


# --- the local read cache ---------------------------------------------------


def file_cache_dir() -> Path:
    """The cache folder: SUITE_FILE_CACHE_DIR, or `file-cache` beside the media folder."""
    configured = getattr(settings, "SUITE_FILE_CACHE_DIR", None)
    if configured:
        return Path(configured)
    return Path(settings.MEDIA_ROOT).parent / "file-cache"


def _cache_path(sha256: str) -> Path:
    return file_cache_dir() / sha256[:2] / sha256


def _cache_files() -> list[Path]:
    root = file_cache_dir()
    return [p for p in root.glob("??/*") if p.is_file()] if root.is_dir() else []


def cache_size() -> int:
    return sum(p.stat().st_size for p in _cache_files())


def clear_cache() -> None:
    for path in _cache_files():
        path.unlink(missing_ok=True)


def _prune_cache() -> None:
    """Keep the cache under SUITE_FILE_CACHE_MAX_BYTES: drop the least recently used."""
    limit = getattr(settings, "SUITE_FILE_CACHE_MAX_BYTES", 500 * 1024 * 1024)
    files = [(p, p.stat()) for p in _cache_files()]
    total = sum(s.st_size for _, s in files)
    if total <= limit:
        return
    for path, stat in sorted(files, key=lambda f: max(f[1].st_atime, f[1].st_mtime)):
        if total <= limit * 0.8:
            break
        path.unlink(missing_ok=True)
        total -= stat.st_size


def _cache_put(sha256: str, data: bytes) -> Path | None:
    """Write to the cache; returns the path, or None if the cache can't be written."""
    path = _cache_path(sha256)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            handle.write(data)
        os.replace(handle.name, path)
        _prune_cache()
    except OSError:
        return None
    return path if path.exists() else None


def _cache_get(sha256: str, size: int) -> Path | None:
    path = _cache_path(sha256)
    try:
        if path.stat().st_size == size:
            os.utime(path)  # recently used: pruned last
            return path
    except OSError:
        pass
    return None


# --- the two places ---------------------------------------------------------


def _disk() -> FileSystemStorage:
    return FileSystemStorage(location=settings.MEDIA_ROOT, base_url=settings.MEDIA_URL)


@deconstructible
class DatabaseStorage(Storage):
    """Files as `filestore.StoredFile` rows. Files left in the media folder
    from before are still found (read-only) until they are moved in."""

    def _row(self, name):
        return _stored_file().objects.filter(name=name).defer("data").first()

    def _open(self, name, mode="rb"):
        if any(flag in mode for flag in "wa+"):
            raise ValueError("Stored files can only be opened for reading.")
        row = self._row(name)
        if row is None:
            disk = _disk()
            if disk.exists(name):
                return disk.open(name, mode)
            raise FileNotFoundError(name)
        cached = _cache_get(row.sha256, row.size)
        if cached is None:
            data = bytes(
                _stored_file().objects.filter(pk=row.pk).values_list("data", flat=True).get()
            )
            cached = _cache_put(row.sha256, data)
            if cached is None:
                return ContentFile(data, name=name)
        return File(open(cached, "rb"), name=name)  # noqa: SIM115 (the caller closes it)

    def _save(self, name, content):
        data = _read_all(content)
        sha256 = hashlib.sha256(data).hexdigest()
        _stored_file().objects.create(
            name=name,
            content_type=_content_type(name, content),
            size=len(data),
            sha256=sha256,
            data=data,
        )
        _cache_put(sha256, data)
        return name

    def delete(self, name):
        for row in _stored_file().objects.filter(name=name).defer("data"):
            row.delete()  # one at a time, so each is audited
        _disk().delete(name)

    def exists(self, name):
        return _stored_file().objects.filter(name=name).exists() or _disk().exists(name)

    def size(self, name):
        row = self._row(name)
        if row is None:
            return _disk().size(name)
        return row.size

    def url(self, name):
        return _disk().url(name)

    def listdir(self, path):
        prefix = str(PurePosixPath(path)).strip("./")
        prefix = f"{prefix}/" if prefix else ""
        dirs, files = set(), set()
        names = (
            _stored_file().objects.filter(name__startswith=prefix).values_list("name", flat=True)
        )
        for name in names:
            rest = name[len(prefix) :]
            if "/" in rest:
                dirs.add(rest.split("/", 1)[0])
            else:
                files.add(rest)
        disk = _disk()
        if disk.exists(path or "."):
            disk_dirs, disk_files = disk.listdir(path or ".")
            dirs.update(disk_dirs)
            files.update(disk_files)
        return sorted(dirs), sorted(files)

    def _time(self, name, field):
        row = self._row(name)
        if row is None:
            return getattr(_disk(), f"get_{field}_time")(name)
        return row.updated_at if field != "created" else row.created_at

    def get_modified_time(self, name):
        return self._time(name, "modified")

    def get_created_time(self, name):
        return self._time(name, "created")

    def get_accessed_time(self, name):
        return self._time(name, "modified")


@deconstructible
class SuiteStorage(Storage):
    """The default storage: the database in team mode, the media folder otherwise.
    Either way, no file over MAX_BYTES (10 MB) is kept."""

    def backend(self) -> Storage:
        return DatabaseStorage() if in_database() else _disk()

    def save(self, name, content, max_length=None):
        if getattr(content, "size", None) is not None and content.size > MAX_BYTES:
            raise FileTooLarge(name)
        return self.backend().save(name, content, max_length=max_length)

    def _open(self, name, mode="rb"):
        return self.backend().open(name, mode)

    def _save(self, name, content):  # pragma: no cover (save() goes to the backend)
        return self.backend()._save(name, content)

    def generate_filename(self, filename):
        return self.backend().generate_filename(filename)

    def get_available_name(self, name, max_length=None):
        return self.backend().get_available_name(name, max_length=max_length)

    def get_valid_name(self, name):
        return self.backend().get_valid_name(name)

    def path(self, name):
        return self.backend().path(name)

    def delete(self, name):
        return self.backend().delete(name)

    def exists(self, name):
        return self.backend().exists(name)

    def listdir(self, path):
        return self.backend().listdir(path)

    def size(self, name):
        return self.backend().size(name)

    def url(self, name):
        return self.backend().url(name)

    def get_accessed_time(self, name):
        return self.backend().get_accessed_time(name)

    def get_created_time(self, name):
        return self.backend().get_created_time(name)

    def get_modified_time(self, name):
        return self.backend().get_modified_time(name)


# --- every file at once: backups, restores, moving in -----------------------


def _local_names() -> list[str]:
    root = Path(settings.MEDIA_ROOT)
    if not root.is_dir():
        return []
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


def local_files() -> list[str]:
    """Files only in this computer's media folder: all of them on a
    single-computer install; in team mode, those not yet in the database."""
    names = _local_names()
    if not in_database() or not names:
        return names
    stored = set(_stored_file().objects.filter(name__in=names).values_list("name", flat=True))
    return [name for name in names if name not in stored]


def all_files() -> list[str]:
    """The name of every stored file, wherever it is kept, sorted."""
    if not in_database():
        return _local_names()
    names = set(_stored_file().objects.values_list("name", flat=True))
    return sorted(names | set(_local_names()))


def open_file(name: str):
    """Open a stored file for reading (a backup copying it)."""
    from django.core.files.storage import default_storage

    return default_storage.open(name, "rb")


def _empty_media_folder() -> Path:
    root = Path(settings.MEDIA_ROOT).resolve()
    root.mkdir(parents=True, exist_ok=True)
    for child in root.iterdir():
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()
    return root


def replace_all(files: Iterable[tuple[str, object]]) -> int:
    """Replace every stored file with `files` ((name, readable file) pairs), as
    a restore does. Names are trusted only within the media folder. The
    restore is audited as a whole, so the files aren't audited one by one."""
    count = 0
    root = _empty_media_folder()
    if not in_database():
        for name, source in files:
            target = (root / name).resolve()
            if root not in target.parents:
                continue  # never write outside the media folder, whatever the name says
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "wb") as dest:
                while chunk := source.read(CHUNK):
                    dest.write(chunk)
            count += 1
        return count
    StoredFile = _stored_file()
    with transaction.atomic():
        StoredFile.objects.all()._raw_delete(StoredFile.objects.db)
        return add_files(files)


def add_files(files: Iterable[tuple[str, object]], *, using: str | None = None) -> int:
    """Put (name, readable file) pairs into the database `using` as stored
    files, as a restore or moving into team mode does (audited as a whole by
    the caller, not file by file). Unsafe names and files over MAX_BYTES are
    skipped. Returns how many were added."""
    StoredFile = _stored_file()
    count = 0
    for name, source in files:
        clean = PurePosixPath(name)
        if clean.is_absolute() or ".." in clean.parts or not clean.parts:
            continue
        try:
            data = _read_all(source)
        except FileTooLarge:
            continue
        StoredFile.objects.using(using).bulk_create([_new_row(str(clean), data)])
        count += 1
    return count


def _new_row(name: str, data: bytes):
    return _stored_file()(
        name=name,
        content_type=_content_type(name),
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        data=data,
    )


def move_local_files_to_database() -> dict:
    """Move the files in this computer's media folder into the database (team
    mode). A file already there under the same name is left alone (and so is
    its local copy); files over MAX_BYTES stay where they are. Local copies of
    the files moved are removed; the move is audited as one entry.
    Returns {"moved": [...], "already": [...], "too_large": [...]}."""
    if not in_database():
        raise RuntimeError("Files are kept on this computer, not in the database.")
    StoredFile = _stored_file()
    root = Path(settings.MEDIA_ROOT)
    result = {"moved": [], "already": [], "too_large": []}
    stored = dict(StoredFile.objects.values_list("name", "sha256"))
    for name in _local_names():
        path = root / name
        if path.stat().st_size > MAX_BYTES:
            result["too_large"].append(name)
            continue
        data = path.read_bytes()
        if name in stored:
            # Kept: this computer's own data may still need it if team mode is switched off.
            result["already"].append(name)
            continue
        StoredFile.objects.bulk_create([_new_row(name, data)])
        path.unlink()
        result["moved"].append(name)
    if result["moved"]:
        from core import audit
        from core.models import AuditEntry

        audit.record(
            AuditEntry.Action.UPDATE,
            object_type="filestore.storedfile",
            object_label="Moved files from this computer into the database",
            changes={"moved": len(result["moved"]), "too_large": result["too_large"]},
        )
    return result


def usage() -> Iterator[dict]:
    """Space taken per kind of file (the first folder of the name)."""
    groups: dict[str, dict] = {}
    if in_database():
        rows = _stored_file().objects.values_list("name", "size")
    else:
        root = Path(settings.MEDIA_ROOT)
        rows = [(name, (root / name).stat().st_size) for name in _local_names()]
    for name, size in rows:
        folder = name.split("/", 1)[0] if "/" in name else ""
        group = groups.setdefault(folder, {"folder": folder, "count": 0, "bytes": 0})
        group["count"] += 1
        group["bytes"] += size
    return iter(sorted(groups.values(), key=lambda g: -g["bytes"]))
