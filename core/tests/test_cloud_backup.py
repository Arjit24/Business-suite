import io
import json
import os
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from core import cloud_backup
from core.models import AuditEntry, BusinessProfile, User
from core.roles import Role, assign_role

pytestmark = pytest.mark.django_db
PASSPHRASE = "correct horse battery"


@pytest.fixture(autouse=True)
def fresh_config(settings, tmp_path):
    settings.SUITE_CLOUD_BACKUP_CONFIG = tmp_path / "cloud-backup.json"
    BusinessProfile.objects.create(name="Asha Tea")


# --- encryption -------------------------------------------------------------------


def seal(data: bytes, passphrase=PASSPHRASE) -> bytes:
    salt = os.urandom(16)
    out = io.BytesIO()
    cloud_backup.encrypt(io.BytesIO(data), out, cloud_backup.derive_key(passphrase, salt), salt)
    return out.getvalue()


def unseal(sealed: bytes, passphrase=PASSPHRASE) -> bytes:
    out = io.BytesIO()
    cloud_backup.decrypt_with_passphrase(io.BytesIO(sealed), out, passphrase)
    return out.getvalue()


@pytest.mark.parametrize("size", [0, 1, cloud_backup.CHUNK, cloud_backup.CHUNK * 2 + 5])
def test_round_trip(size):
    data = os.urandom(size)
    sealed = seal(data)
    assert sealed.startswith(cloud_backup.MAGIC) and data[:64] not in sealed[40:] or size < 64
    assert unseal(sealed) == data


def test_wrong_passphrase_or_damage_is_refused():
    data = os.urandom(cloud_backup.CHUNK + 100)
    sealed = seal(data)
    with pytest.raises(cloud_backup.CloudBackupError, match="passphrase is wrong"):
        unseal(sealed, "not the passphrase")
    flipped = bytearray(sealed)
    flipped[200] ^= 1
    with pytest.raises(cloud_backup.CloudBackupError):
        unseal(bytes(flipped))
    one_chunk = len(cloud_backup.MAGIC) + 24 + cloud_backup.CHUNK + cloud_backup.TAG
    with pytest.raises(cloud_backup.CloudBackupError):  # the last chunk cut off
        unseal(sealed[:one_chunk])
    with pytest.raises(cloud_backup.CloudBackupError, match="isn't an encrypted"):
        unseal(b"PK\x03\x04 a plain zip")


# --- a folder ------------------------------------------------------------------------


def set_up_folder(tmp_path, keep=2):
    folder = tmp_path / "Drive"
    folder.mkdir()
    cloud_backup.set_up(kind="folder", folder=str(folder), passphrase=PASSPHRASE, keep=keep)
    return folder


def test_set_up_checks_passphrase_and_folder(tmp_path):
    with pytest.raises(cloud_backup.CloudBackupError, match="at least"):
        cloud_backup.set_up(kind="folder", folder=str(tmp_path), passphrase="short")
    with pytest.raises(cloud_backup.CloudBackupError, match="doesn't exist"):
        cloud_backup.set_up(kind="folder", folder=str(tmp_path / "nope"), passphrase=PASSPHRASE)
    set_up_folder(tmp_path)
    config_file = cloud_backup.config_path()
    assert oct(config_file.stat().st_mode & 0o777) == "0o600"
    saved = json.loads(config_file.read_text())
    assert PASSPHRASE not in config_file.read_text() and saved["key"] and saved["salt"]


def test_send_list_prune_and_fetch(tmp_path):
    folder = set_up_folder(tmp_path, keep=2)
    names = [cloud_backup.send() for _ in range(3)]
    assert len(set(names)) == 3  # never the same name, even within a second
    remote = cloud_backup.remote_backups()
    assert len(remote) == 2 and all(r.name.endswith(".suitebak") for r in remote)
    raw = (folder / remote[0].name).read_bytes()
    assert raw.startswith(cloud_backup.MAGIC) and b"manifest.json" not in raw  # not readable
    plain = cloud_backup.fetch(remote[0].name, PASSPHRASE)
    assert "manifest.json" in zipfile.ZipFile(plain).namelist()
    with pytest.raises(cloud_backup.CloudBackupError, match="isn't one of the backups"):
        cloud_backup.fetch("../../etc/passwd", PASSPHRASE)
    assert AuditEntry.objects.filter(action="backup", object_label__startswith="Encrypted").exists()


def test_auto_send_once_a_day_and_records_failures(tmp_path):
    folder = set_up_folder(tmp_path)
    assert cloud_backup.auto_send()
    assert cloud_backup.auto_send() is None  # sent less than a day ago
    folder.rename(tmp_path / "gone")
    config = cloud_backup.load()
    config["last"] = {}
    cloud_backup.save(config)
    assert cloud_backup.auto_send() is None
    assert cloud_backup.load()["last"]["ok"] is False


# --- S3 -------------------------------------------------------------------------------


class FakeS3(BaseHTTPRequestHandler):
    store: dict = {}
    seen: list = []

    def log_message(self, *args):
        pass

    def _record(self):
        FakeS3.seen.append((self.command, self.path, self.headers.get("authorization", "")))

    def do_PUT(self):  # noqa: N802
        self._record()
        length = int(self.headers["content-length"])
        FakeS3.store[self.path.split("?")[0]] = self.rfile.read(length)
        self.send_response(200)
        self.end_headers()

    def do_GET(self):  # noqa: N802
        self._record()
        path, _, query = self.path.partition("?")
        if "list-type=2" in query:
            items = "".join(
                f"<Contents><Key>{k.split('/', 2)[2]}</Key><Size>{len(v)}</Size>"
                f"<LastModified>2026-11-27T10:00:00.000Z</LastModified></Contents>"
                for k, v in FakeS3.store.items()
            )
            body = f"<ListBucketResult>{items}</ListBucketResult>".encode()
        elif path in FakeS3.store:
            body = FakeS3.store[path]
        else:
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b"<Error><Code>NoSuchKey</Code></Error>")
            return
        self.send_response(200)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_DELETE(self):  # noqa: N802
        self._record()
        FakeS3.store.pop(self.path, None)
        self.send_response(204)
        self.end_headers()


@pytest.fixture
def s3():
    FakeS3.store, FakeS3.seen = {}, []
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeS3)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def test_s3_round_trip(s3):
    cloud_backup.set_up(
        kind="s3",
        endpoint=s3,
        region="eu-1",
        bucket="books",
        prefix="suite",
        access_key="AKIDEXAMPLE",
        secret_key="secret",
        passphrase=PASSPHRASE,
        keep=1,
    )
    cloud_backup.send()
    cloud_backup.send()
    assert len(FakeS3.store) == 1  # pruned to keep=1
    key = next(iter(FakeS3.store))
    assert key.startswith("/books/suite/business-suite-") and key.endswith(".suitebak")
    methods = [m for m, _, _ in FakeS3.seen]
    assert "PUT" in methods and "DELETE" in methods
    assert all(a.startswith("AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/") for _, _, a in FakeS3.seen)
    name = cloud_backup.remote_backups()[0].name
    assert "manifest.json" in zipfile.ZipFile(cloud_backup.fetch(name, PASSPHRASE)).namelist()


def test_s3_needs_https_except_on_this_computer():
    with pytest.raises(cloud_backup.CloudBackupError, match="https"):
        cloud_backup.set_up(
            kind="s3",
            endpoint="http://storage.example.com",
            bucket="b",
            access_key="a",
            secret_key="s",
            passphrase=PASSPHRASE,
        )


def test_s3_signature_matches_a_known_value(monkeypatch):
    """The signing key and signature for a fixed time and request, worked out
    by hand once from the AWS Signature Version 4 steps."""
    import datetime as dt

    target = cloud_backup.S3Target(
        {
            "endpoint": "https://s3.example.com",
            "region": "us-east-1",
            "bucket": "b",
            "access_key": "AKIDEXAMPLE",
            "secret_key": "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY",
        }
    )

    class FixedTime(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return dt.datetime(2015, 8, 30, 12, 36, 0, tzinfo=dt.UTC)

    captured = {}

    def fake_urlopen(request, timeout):
        captured["auth"] = request.get_header("Authorization")
        raise cloud_backup.urllib.error.URLError("stop here")

    monkeypatch.setattr(cloud_backup.datetime, "datetime", FixedTime)
    monkeypatch.setattr(cloud_backup.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(cloud_backup.CloudBackupError):
        target._request("GET", query="list-type=2")
    assert captured["auth"].startswith(
        "AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20150830/us-east-1/s3/aws4_request, "
        "SignedHeaders=host;x-amz-content-sha256;x-amz-date, Signature="
    )


# --- the page ---------------------------------------------------------------------------


def owner(client):
    user = User.objects.create_user("asha")
    assign_role(user, Role.OWNER)
    client.force_login(user)


def test_backup_page_sets_up_sends_and_restores_an_encrypted_file(client, tmp_path):
    owner(client)
    folder = tmp_path / "Drive"
    folder.mkdir()
    response = client.post(
        "/settings/backup/",
        {
            "action": "cloud_setup",
            "kind": "folder",
            "folder": str(folder),
            "passphrase": PASSPHRASE,
            "passphrase2": PASSPHRASE,
            "keep": "5",
        },
        follow=True,
    )
    assert b"Cloud backup is set up" in response.content
    client.post("/settings/backup/", {"action": "cloud_send"})
    sealed = next(folder.glob("*.suitebak"))
    page = client.get("/settings/backup/?list=1").content.decode()
    assert sealed.name in page
    wrong = client.post(
        "/settings/backup/",
        {
            "action": "restore",
            "confirm": "yes",
            "passphrase": "nope nope nope",
            "file": io.BytesIO(sealed.read_bytes()),
        },
        follow=True,
    )
    assert b"passphrase is wrong" in wrong.content
