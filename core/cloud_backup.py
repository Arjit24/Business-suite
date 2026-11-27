"""Encrypted backups sent off the computer: to a folder (a Google Drive,
Dropbox or OneDrive folder, a USB disk, a network share) or to S3-compatible
storage (AWS S3, Backblaze B2, Cloudflare R2, Wasabi, MinIO).

Each backup is encrypted here before it leaves, with AES-256-GCM and a key
made from a passphrase the Owner chooses (scrypt). The storage never sees
the data or the passphrase. To restore on a new computer you need the
passphrase; without it nobody, including us, can read the backups.

The settings, the storage keys and the derived encryption key live in
SUITE_CLOUD_BACKUP_CONFIG (in the data folder, readable only by this user),
never in the database, so they aren't inside the backups themselves.

File format (".suitebak"): MAGIC, the scrypt salt (16 bytes), a nonce prefix
(8 bytes), then the backup zip in 1 MiB chunks, each sealed with AES-GCM
under nonce = prefix + chunk number and with the header, the chunk number
and a "last chunk" flag as associated data, so chunks can't be dropped,
reordered or cut short without the restore noticing.
"""

import base64
import contextlib
import datetime
import hashlib
import hmac
import io
import json
import os
import secrets
import shutil
import struct
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from django.conf import settings
from django.utils import timezone

from core import audit
from core.backup import BackupError, write_backup
from core.models import AuditEntry

MAGIC = b"SUITEBAK1\n"
SUFFIX = ".suitebak"
CHUNK = 1024 * 1024
TAG = 16
SCRYPT = {"n": 2**15, "r": 8, "p": 1, "maxmem": 64 * 1024 * 1024}
MIN_PASSPHRASE = 12
DEFAULT_KEEP = 30


class CloudBackupError(BackupError):
    """Something went wrong; the message is safe to show."""


# --- encryption -------------------------------------------------------------------


def derive_key(passphrase: str, salt: bytes) -> bytes:
    return hashlib.scrypt(passphrase.encode("utf-8"), salt=salt, dklen=32, **SCRYPT)


def _aead(key: bytes):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    return AESGCM(key)


def _aad(header: bytes, index: int, last: bool) -> bytes:
    return header + struct.pack(">I?", index, last)


def encrypt(source, target, key: bytes, salt: bytes) -> None:
    """Encrypt the open binary file `source` into `target`."""
    prefix = secrets.token_bytes(8)
    header = MAGIC + salt + prefix
    target.write(header)
    aead = _aead(key)
    index = 0
    chunk = source.read(CHUNK)
    while True:
        following = source.read(CHUNK)
        last = not following
        nonce = prefix + struct.pack(">I", index)
        target.write(aead.encrypt(nonce, chunk, _aad(header, index, last)))
        if last:
            break
        chunk, index = following, index + 1


def read_salt(source) -> bytes:
    header = source.read(len(MAGIC) + 16)
    source.seek(0)
    if not header.startswith(MAGIC) or len(header) < len(MAGIC) + 16:
        raise CloudBackupError("This isn't an encrypted Business Suite backup.")
    return header[len(MAGIC) :]


def decrypt(source, target, key: bytes) -> None:
    """Decrypt `source` into `target`; refuses a wrong key or a damaged file."""
    from cryptography.exceptions import InvalidTag

    header = source.read(len(MAGIC) + 24)
    if not header.startswith(MAGIC) or len(header) != len(MAGIC) + 24:
        raise CloudBackupError("This isn't an encrypted Business Suite backup.")
    prefix = header[-8:]
    aead = _aead(key)
    index = 0
    sealed = source.read(CHUNK + TAG)
    while sealed:
        following = source.read(CHUNK + TAG)
        last = not following
        nonce = prefix + struct.pack(">I", index)
        try:
            target.write(aead.decrypt(nonce, sealed, _aad(header, index, last)))
        except InvalidTag:
            raise CloudBackupError(
                "Can't decrypt this backup: the passphrase is wrong or the file is damaged."
            ) from None
        sealed, index = following, index + 1
    if index == 0:
        raise CloudBackupError("This backup file is empty.")


def decrypt_with_passphrase(source, target, passphrase: str) -> None:
    decrypt(source, target, derive_key(passphrase, read_salt(source)))


# --- where backups go -----------------------------------------------------------------


@dataclass
class Remote:
    name: str
    size: int
    modified: datetime.datetime | None


class FolderTarget:
    """A folder on this computer or the network, e.g. one Google Drive syncs."""

    def __init__(self, config):
        self.root = Path(config.get("folder", "")).expanduser()

    def check(self) -> None:
        if not str(self.root) or not self.root.is_absolute():
            raise CloudBackupError(
                "Choose a full folder path, like /Users/you/Google Drive/Backups."
            )
        if not self.root.is_dir():
            raise CloudBackupError(f"The folder {self.root} doesn't exist.")
        probe = self.root / f".suite-write-test-{secrets.token_hex(4)}"
        try:
            probe.write_bytes(b"ok")
            probe.unlink()
        except OSError as error:
            raise CloudBackupError(f"Can't write to {self.root}: {error.strerror}.") from error

    def upload(self, path: Path, name: str) -> None:
        partial = self.root / f"{name}.partial"
        shutil.copyfile(path, partial)
        os.replace(partial, self.root / name)

    def download(self, name: str, target) -> None:
        with open(self.root / _safe(name), "rb") as source:
            shutil.copyfileobj(source, target)

    def list(self) -> list[Remote]:
        found = []
        for path in self.root.glob(f"*{SUFFIX}"):
            stat = path.stat()
            modified = datetime.datetime.fromtimestamp(stat.st_mtime, tz=datetime.UTC)
            found.append(Remote(path.name, stat.st_size, modified))
        return sorted(found, key=lambda r: r.name, reverse=True)

    def delete(self, name: str) -> None:
        (self.root / _safe(name)).unlink(missing_ok=True)


class S3Target:
    """S3-compatible storage, spoken to directly (Signature Version 4)."""

    def __init__(self, config):
        endpoint = (config.get("endpoint") or "").strip().rstrip("/")
        if endpoint and "://" not in endpoint:
            endpoint = "https://" + endpoint
        self.endpoint = endpoint or "https://s3.amazonaws.com"
        self.region = (config.get("region") or "us-east-1").strip()
        self.bucket = (config.get("bucket") or "").strip()
        self.prefix = (config.get("prefix") or "").strip().strip("/")
        self.access_key = (config.get("access_key") or "").strip()
        self.secret_key = config.get("secret_key") or ""

    # path-style URLs (https://endpoint/bucket/key) work with every provider
    def _url(self, key="", query=""):
        path = f"/{self.bucket}" + (f"/{urllib.parse.quote(key, safe='/-_.~')}" if key else "")
        return f"{self.endpoint}{path}", path, query

    def _key(self, name):
        return f"{self.prefix}/{name}" if self.prefix else name

    def _request(self, method, key="", query="", body=b"", stream=None):
        url, path, query = self._url(key, query)
        now = datetime.datetime.now(datetime.UTC)
        amz_date, day = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
        host = urllib.parse.urlsplit(self.endpoint).netloc
        payload = "UNSIGNED-PAYLOAD" if stream is not None else hashlib.sha256(body).hexdigest()
        headers = {"host": host, "x-amz-content-sha256": payload, "x-amz-date": amz_date}
        signed = ";".join(sorted(headers))
        canonical = "\n".join(
            [
                method,
                path,
                _canonical_query(query),
                "".join(f"{k}:{headers[k]}\n" for k in sorted(headers)),
                signed,
                payload,
            ]
        )
        scope = f"{day}/{self.region}/s3/aws4_request"
        to_sign = "\n".join(
            ["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()]
        )
        key_bytes = ("AWS4" + self.secret_key).encode()
        for part in (day, self.region, "s3", "aws4_request"):
            key_bytes = hmac.new(key_bytes, part.encode(), hashlib.sha256).digest()
        signature = hmac.new(key_bytes, to_sign.encode(), hashlib.sha256).hexdigest()
        headers["authorization"] = (
            f"AWS4-HMAC-SHA256 Credential={self.access_key}/{scope}, "
            f"SignedHeaders={signed}, Signature={signature}"
        )
        data = stream if stream is not None else (body or None)
        request = urllib.request.Request(  # noqa: S310 (https endpoint set by the Owner)
            url + (f"?{query}" if query else ""), data=data, method=method, headers=headers
        )
        if stream is not None:
            request.add_header("content-length", str(os.fstat(stream.fileno()).st_size))
        try:
            return urllib.request.urlopen(request, timeout=120)  # noqa: S310 (https URL set by the Owner)
        except urllib.error.HTTPError as error:
            detail = error.read(500).decode("utf-8", "replace")
            code = _xml_value(detail, "Code") or error.reason
            raise CloudBackupError(f"The storage said no ({error.code} {code}).") from error
        except urllib.error.URLError as error:
            raise CloudBackupError(f"Can't reach {host}: {error.reason}.") from error

    def check(self) -> None:
        if not (self.bucket and self.access_key and self.secret_key):
            raise CloudBackupError("Fill in the bucket, access key and secret key.")
        if not self.endpoint.startswith("https://") and not _is_local(self.endpoint):
            raise CloudBackupError("Use an https:// endpoint so the keys aren't sent in the clear.")
        self._request("GET", query=_query({"list-type": "2", "max-keys": "1"})).close()

    def upload(self, path: Path, name: str) -> None:
        with open(path, "rb") as source:
            self._request("PUT", self._key(name), stream=source).close()

    def download(self, name: str, target) -> None:
        with self._request("GET", self._key(_safe(name))) as response:
            shutil.copyfileobj(response, target)

    def list(self) -> list[Remote]:
        params = {"list-type": "2"}
        if self.prefix:
            params["prefix"] = self.prefix + "/"
        with self._request("GET", query=_query(params)) as response:
            text = response.read().decode("utf-8", "replace")
        found = []
        for block in text.split("<Contents>")[1:]:
            key = _xml_value(block, "Key")
            name = key.rsplit("/", 1)[-1]
            if not name.endswith(SUFFIX):
                continue
            modified = _xml_value(block, "LastModified")
            when = None
            with contextlib.suppress(ValueError):
                when = datetime.datetime.fromisoformat(modified.replace("Z", "+00:00"))
            found.append(Remote(name, int(_xml_value(block, "Size") or 0), when))
        return sorted(found, key=lambda r: r.name, reverse=True)

    def delete(self, name: str) -> None:
        self._request("DELETE", self._key(_safe(name))).close()


TARGETS = {"folder": FolderTarget, "s3": S3Target}


def _query(params: dict) -> str:
    return urllib.parse.urlencode(sorted(params.items()), quote_via=urllib.parse.quote)


def _canonical_query(query: str) -> str:
    pairs = urllib.parse.parse_qsl(query, keep_blank_values=True)
    return "&".join(
        f"{urllib.parse.quote(k, safe='-_.~')}={urllib.parse.quote(v, safe='-_.~')}"
        for k, v in sorted(pairs)
    )


def _xml_value(text: str, tag: str) -> str:
    start = text.find(f"<{tag}>")
    end = text.find(f"</{tag}>", start)
    return text[start + len(tag) + 2 : end] if start != -1 and end != -1 else ""


def _is_local(endpoint: str) -> bool:
    host = urllib.parse.urlsplit(endpoint).hostname or ""
    return host in ("localhost", "127.0.0.1", "::1") or host.endswith(".localhost")


def _safe(name: str) -> str:
    """Only our own file names: no paths."""
    if not name.endswith(SUFFIX) or "/" in name or "\\" in name or name.startswith("."):
        raise CloudBackupError("That isn't one of the backups.")
    return name


# --- settings -----------------------------------------------------------------------------


def config_path() -> Path:
    return Path(settings.SUITE_CLOUD_BACKUP_CONFIG)


def load() -> dict:
    try:
        return json.loads(config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save(config: dict) -> None:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(config, handle, indent=2)
    os.replace(temporary, path)


def is_set_up() -> bool:
    config = load()
    return bool(config.get("kind") in TARGETS and config.get("key"))


def target(config=None):
    config = config if config is not None else load()
    kind = config.get("kind")
    if kind not in TARGETS:
        raise CloudBackupError("Cloud backup isn't set up.")
    return TARGETS[kind](config)


def set_up(*, kind, passphrase, keep=DEFAULT_KEEP, user=None, **options) -> None:
    """Check the storage works, then save the settings with a key made from
    the passphrase. Changing the passphrase only affects new backups."""
    if len(passphrase or "") < MIN_PASSPHRASE:
        raise CloudBackupError(f"Use a passphrase of at least {MIN_PASSPHRASE} characters.")
    previous = load()
    config = {
        "kind": kind,
        "keep": max(1, int(keep)),
        **{k: v for k, v in options.items() if v is not None},
    }
    if kind == "s3" and not config.get("secret_key"):
        config["secret_key"] = previous.get("secret_key", "")  # kept when left empty
    target(config).check()
    salt = secrets.token_bytes(16)
    config["salt"] = base64.b64encode(salt).decode()
    config["key"] = base64.b64encode(derive_key(passphrase, salt)).decode()
    config["set_up_at"] = timezone.now().isoformat()
    config["last"] = previous.get("last", {})
    save(config)
    audit.record(
        AuditEntry.Action.UPDATE,
        object_type="cloud_backup",
        object_label=f"Cloud backup to {describe(config)}",
        changes={"kind": kind, "keep": config["keep"]},
        user=user,
    )


def turn_off(*, user=None) -> None:
    config_path().unlink(missing_ok=True)
    audit.record(
        AuditEntry.Action.DELETE, object_type="cloud_backup", object_label="Cloud backup", user=user
    )


def describe(config=None) -> str:
    config = config if config is not None else load()
    if config.get("kind") == "folder":
        return config.get("folder", "")
    if config.get("kind") == "s3":
        host = urllib.parse.urlsplit(S3Target(config).endpoint).netloc
        prefix = f"/{config['prefix'].strip('/')}" if config.get("prefix") else ""
        return f"{config.get('bucket', '')}{prefix} at {host}"
    return ""


# --- sending and restoring -------------------------------------------------------------------


def send(*, user=None, automatic=False) -> str:
    """Make a backup, encrypt it, send it, and keep only the newest `keep`.
    Returns the remote file name."""
    config = load()
    if not is_set_up():
        raise CloudBackupError("Cloud backup isn't set up.")
    remote = target(config)
    key = base64.b64decode(config["key"])
    salt = base64.b64decode(config["salt"])
    # The time, then a random part: two sends in the same second never collide.
    name = f"business-suite-{timezone.localtime():%Y%m%d-%H%M%S}-{secrets.token_hex(3)}{SUFFIX}"
    work = Path(tempfile.mkdtemp(prefix="suite-cloud-"))
    try:
        plain, sealed = work / "backup.zip", work / name
        with open(plain, "wb") as handle:
            write_backup(handle)
        with open(plain, "rb") as source, open(sealed, "wb") as out:
            encrypt(source, out, key, salt)
        plain.unlink()
        remote.upload(sealed, name)
        size = sealed.stat().st_size
    finally:
        shutil.rmtree(work, ignore_errors=True)
    for old in remote.list()[config.get("keep", DEFAULT_KEEP) :]:
        remote.delete(old.name)
    config["last"] = {"at": timezone.now().isoformat(), "name": name, "size": size, "ok": True}
    save(config)
    audit.record(
        AuditEntry.Action.BACKUP,
        object_type="backup",
        object_label=f"Encrypted backup sent to {describe(config)}",
        changes={"file": name, "automatic": automatic},
        user=user,
    )
    return name


def note_failure(error: Exception) -> None:
    config = load()
    if config:
        config["last"] = {"at": timezone.now().isoformat(), "ok": False, "error": str(error)}
        save(config)


def remote_backups() -> list[Remote]:
    return target().list()


def fetch(name: str, passphrase: str) -> io.BytesIO:
    """Download one backup and decrypt it with the passphrase: the backup zip,
    ready for core.backup.restore."""
    sealed = tempfile.TemporaryFile()  # noqa: SIM115 (closed in finally)
    try:
        target().download(_safe(name), sealed)
        sealed.seek(0)
        plain = io.BytesIO()
        decrypt_with_passphrase(sealed, plain, passphrase)
    finally:
        sealed.close()
    plain.seek(0)
    return plain


def auto_send() -> str | None:
    """The daily automatic copy (desktop launcher, `manage.py backup
    --if-due`): send one if set up and the last is over a day old."""
    if not is_set_up():
        return None
    last = load().get("last", {})
    if last.get("ok") and last.get("at"):
        with contextlib.suppress(ValueError):
            when = datetime.datetime.fromisoformat(last["at"])
            if timezone.now() - when < datetime.timedelta(hours=23):
                return None
    try:
        return send(automatic=True)
    except Exception as error:  # noqa: BLE001 (must never stop the app; recorded for the page)
        note_failure(error)
        return None
