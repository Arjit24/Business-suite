"""People's private details and documents, encrypted (Phase 7 step 10).

The business has one **HR key** (AES-256). It is never stored: it exists
only sealed (`Seal`, no employee) to the key pair (core.user_keys) of each
person allowed to see every private record: active Owners and holders of
`people.manage_people`. Each employee's details have their own **record
key**, kept under the HR key and also sealed to that employee's own key
pair, so a person opens their own record and nobody else's. Notes are under
the HR key only (Managers, never the person). Document files are under the
record key.

Opening needs the person's private key, held in memory only while they're
signed in, so every page here works with the keys of whoever is signed in
(`user_keys.private_keys()`).

Keeping the seals in step (`sync`, the "keys.sync" hook) runs whenever
someone who holds the HR key signs in or opens their key again, and right
after an Owner adds someone, changes a role, switches someone off or resets
a password. It:

- makes the HR key the first time an Owner signs in (if none exists), and
  encrypts what was waiting in the clear (details from before this step, or
  sample data), documents included;
- seals the HR key to everyone newly allowed, and each record key to its
  employee, using their public keys (they needn't be signed in);
- removes seals from people no longer allowed (never the last one that
  opens it) and from keys retired after a reset, once the new key has one.

Nothing is ever lost on a reset: a retired key keeps its seals until the
person's new key has them (core.user_keys).
"""

import json
import logging
from datetime import date

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from django.db.models import Q

from core import request_cache, user_keys
from core.roles import Role, has_role
from modules.people.models import PRIVATE_FIELDS, Document, HRKey, PrivateRecord, Seal

log = logging.getLogger(__name__)

MANAGE = "people.manage_people"
HR_CONTEXT = "people:hr-key"
KNOWN = b"orvel-people-hr-key"
DETAILS = tuple(name for name in PRIVATE_FIELDS if name != "notes")


class Locked(Exception):
    """The HR data exists but the person here can't open it; the message says why."""


def _context(kind: str, pk) -> str:
    return f"people:{kind}:{pk}"


def _entitled(user) -> bool:
    return user is not None and user.is_active and user.has_perm(MANAGE)


def exists() -> bool:
    return HRKey.objects.exists()


# --- opening ------------------------------------------------------------------------


def _open_seal(seals, keys: dict, context: str) -> bytes | None:
    for found in seals:
        private = keys.get(str(found.user_key_id))
        if private is None:
            continue
        try:
            return user_keys.open_sealed(private, found.data, context)
        except user_keys.CantOpen:
            continue
    return None


def hr_key() -> bytes | None:
    """The HR key, if the person signed in here holds it."""
    keys = user_keys.private_keys()
    if not keys:
        return None

    def find():
        seals = Seal.objects.filter(employee=None, user_key_id__in=list(keys))
        return _open_seal(seals, keys, HR_CONTEXT)

    return request_cache.cached("people.hr_key:" + ",".join(sorted(keys)), find)


def _new_record_key(record: PrivateRecord, hr: bytes) -> bytes:
    secret = user_keys.new_secret()
    record.record_key = user_keys.encrypt(hr, secret, _context("record-key", record.employee_id))
    return secret


def record_key(record: PrivateRecord, hr: bytes | None = None) -> bytes | None:
    """The record's own key: through the HR key, or sealed to the person here."""
    hr = hr or hr_key()
    if hr is not None and record.record_key:
        context = _context("record-key", record.employee_id)
        return user_keys.decrypt(hr, record.record_key, context)
    keys = user_keys.private_keys()
    if not keys:
        return None
    seals = Seal.objects.filter(employee_id=record.employee_id, user_key_id__in=list(keys))
    return _open_seal(seals, keys, _context("record", record.employee_id))


def ensure_hr_key(user) -> bytes | None:
    """The HR key; made the first time an Owner whose key is open asks for
    it, when there isn't one yet."""
    found = hr_key()
    if found is not None or not has_role(user, Role.OWNER) or exists():
        return found
    key = user_keys.current_key(user)
    private = user_keys.private_keys(user).get(str(key.pk)) if key else None
    if private is None:
        return None
    secret = user_keys.new_secret()
    try:
        with transaction.atomic():
            HRKey.objects.create(known=user_keys.encrypt(secret, KNOWN, "people:known"))
            Seal.objects.create(
                user_key=key, data=user_keys.seal(key.public_key, secret, HR_CONTEXT)
            )
    except IntegrityError:  # another Owner made one a moment ago
        return None
    request_cache.forget()
    return secret


# --- reading and writing ---------------------------------------------------------------


def blank() -> dict:
    return {name: None if name == "birthday" else "" for name in PRIVATE_FIELDS}


def _plain(values: dict) -> dict:
    out = {}
    for name in DETAILS:
        value = values.get(name)
        if isinstance(value, date):
            value = value.isoformat()
        out[name] = value or ""
    return out


def _typed(values: dict) -> dict:
    out = blank()
    for name in DETAILS:
        value = values.get(name) or out[name]
        if name == "birthday" and isinstance(value, str):
            try:
                value = date.fromisoformat(value)
            except ValueError:
                value = None
        out[name] = value
    return out


def read(employee, *, notes: bool) -> dict | None:
    """The employee's private details ({} filled with blanks when there are
    none; notes only with `notes`), or None when they're locked to the
    person here."""
    found = PrivateRecord.objects.filter(employee=employee)
    if not notes:
        found = found.defer("waiting_notes", "notes")  # team mode: not theirs to read
    record = found.first()
    if record is None:
        return blank()
    values = _typed(record.waiting or {})
    if record.details:
        key = record_key(record)
        if key is None:
            return None
        context = _context("details", employee.pk)
        values = _typed(json.loads(user_keys.decrypt(key, record.details, context)))
    if notes:
        values["notes"] = record.waiting_notes
        if record.notes:
            hr = hr_key()
            if hr is None:
                return None
            context = _context("notes", employee.pk)
            values["notes"] = user_keys.decrypt(hr, record.notes, context).decode()
    return values


def _actor():
    """The person whose keys are open here, if anyone's."""
    held = user_keys.current()
    if held is None or not held.keys:
        return None
    return get_user_model().objects.filter(pk=held.user_id, is_active=True).first()


def _hr_or_wait() -> bytes | None:
    """The HR key (made now if an Owner is here and there's none yet, e.g.
    People was switched on after they signed in), or None when there's none
    yet (things wait in the clear as before). Locked when there is one this
    person can't open."""
    found = hr_key()
    if found is None and not exists():
        actor = _actor()
        found = ensure_hr_key(actor) if actor is not None else None
    if found is None and exists():
        raise Locked(
            "Private details are locked for you, so they can't be changed here. "
            "Unlock them first (Settings → Unlock), or ask an Owner."
        )
    return found


def write(employee, values: dict, *, hr: bytes | None = None) -> None:
    """Save the employee's private details (`manage_people`). Locked when
    the HR key exists and isn't open here."""
    hr = hr or _hr_or_wait()
    record = PrivateRecord.objects.filter(employee=employee).first()
    record = record or PrivateRecord(employee=employee)
    details, notes = _plain(values), (values.get("notes") or "").strip()
    if hr is None:  # before any Owner has signed in since the update
        record.waiting, record.waiting_notes = details, notes
        record.save()
        return
    key = record_key(record, hr) if record.record_key else _new_record_key(record, hr)
    record.details = user_keys.encrypt(
        key, json.dumps(details).encode(), _context("details", employee.pk)
    )
    record.notes = (
        user_keys.encrypt(hr, notes.encode(), _context("notes", employee.pk)) if notes else ""
    )
    record.waiting, record.waiting_notes = None, ""
    record.save()
    _seal_record(record, key, user_keys.current_key(employee.user) if employee.user_id else None)


def _document_key(employee, hr: bytes) -> bytes:
    record = PrivateRecord.objects.filter(employee=employee).first()
    if record is not None and record.record_key:
        return record_key(record, hr)
    record = record or PrivateRecord(employee=employee)
    key = _new_record_key(record, hr)
    record.save()
    _seal_record(record, key, user_keys.current_key(employee.user) if employee.user_id else None)
    return key


def add_document(document: Document, upload) -> Document:
    """Save a new document, its file encrypted under the record key (or as
    it is, before any Owner has signed in since the update)."""
    hr = _hr_or_wait()
    if hr is None:
        document.save()
        return document
    content = b"".join(upload.chunks())
    key = _document_key(document.employee, hr)
    document.file = ContentFile(
        user_keys.encrypt_bytes(key, content, _context("document", document.pk)), name=upload.name
    )
    document.sealed = True
    document.save()
    return document


def document_bytes(document: Document) -> bytes | None:
    """The file's contents, or None when it's locked to the person here."""
    with document.file.storage.open(document.file.name, "rb") as handle:
        content = handle.read()
    if not document.sealed:
        return content
    found = PrivateRecord.objects.defer("waiting_notes")  # team mode: Managers' only
    record = found.filter(employee_id=document.employee_id).first()
    key = record_key(record) if record is not None else None
    if key is None:
        return None
    return user_keys.decrypt_bytes(key, content, _context("document", document.pk))


# --- keeping the seals in step -----------------------------------------------------------


def _seal_record(record: PrivateRecord, key: bytes, user_key) -> None:
    if user_key is None:
        return
    if not Seal.objects.filter(user_key=user_key, employee_id=record.employee_id).exists():
        Seal.objects.create(
            user_key=user_key,
            employee_id=record.employee_id,
            data=user_keys.seal(user_key.public_key, key, _context("record", record.employee_id)),
        )


def _encrypt_waiting(hr: bytes) -> None:
    waiting = PrivateRecord.objects.filter(
        Q(waiting__isnull=False) | ~Q(waiting_notes="")
    ).select_related("employee", "employee__user")
    for record in waiting:
        values = {**(record.waiting or {}), "notes": record.waiting_notes}
        write(record.employee, values, hr=hr)
    for document in Document.objects.filter(sealed=False).select_related("employee"):
        try:
            with document.file.storage.open(document.file.name, "rb") as handle:
                content = handle.read()
        except OSError:
            log.warning("Document %s has no file; left as it is", document.pk)
            continue
        key = _document_key(document.employee, hr)
        old = document.file.name
        encrypted = user_keys.encrypt_bytes(key, content, _context("document", document.pk))
        document.file.save(old.rsplit("/", 1)[-1], ContentFile(encrypted), save=False)
        document.sealed = True
        document.save(update_fields=["file", "sealed", "updated_at"])
        document.file.storage.delete(old)


def _share(hr: bytes) -> None:
    """Seal the HR key and record keys to whoever should have them; take
    them from whoever shouldn't."""
    from core.models import UserKey

    current = {
        key.user_id: key for key in UserKey.objects.filter(retired_at=None, user__is_active=True)
    }
    entitled = {
        user.pk for user in get_user_model().objects.filter(is_active=True) if _entitled(user)
    }
    seals = list(Seal.objects.filter(employee=None).select_related("user_key"))
    have = {found.user_key_id for found in seals}
    for user_id in entitled:
        key = current.get(user_id)
        if key is not None and key.pk not in have:
            Seal.objects.create(user_key=key, data=user_keys.seal(key.public_key, hr, HR_CONTEXT))
            have.add(key.pk)
    # Never take the last one away that an allowed person's current key opens.
    if any(current.get(user_id) and current[user_id].pk in have for user_id in entitled):
        for found in seals:
            owner = found.user_key.user_id
            if owner not in entitled or (found.user_key.retired_at and owner in current):
                found.delete()

    own = {}
    for found in Seal.objects.exclude(employee=None).select_related("user_key"):
        own.setdefault(found.employee_id, []).append(found)
    records = PrivateRecord.objects.exclude(record_key="").select_related("employee")
    for record in records:
        user_id = record.employee.user_id
        key = current.get(user_id) if user_id else None
        sealed = own.get(record.employee_id, [])
        if key is not None and not any(found.user_key_id == key.pk for found in sealed):
            _seal_record(record, record_key(record, hr), key)
        for found in sealed:
            if found.user_key.user_id != user_id or (found.user_key.retired_at and key):
                found.delete()


def sync(user=None) -> None:
    """The "keys.sync" hook (see the top of this module)."""
    actor = _actor()
    if actor is None:
        return
    hr = ensure_hr_key(actor)
    if hr is None:
        return
    with transaction.atomic():
        _encrypt_waiting(hr)
        _share(hr)
    request_cache.forget()


# --- what to tell people ----------------------------------------------------------------


def why_locked(user, *, own: bool = False) -> str:
    """Why the private details are locked to this person, in plain words."""
    if not user_keys.private_keys(user):
        return "Private details are locked until you type your password again."
    if user_keys.locked_to_old_keys(user):
        return (
            "Private details are locked to your password from before it was reset. "
            "Unlock them with that old password, or they open again once "
            + ("a Manager or Owner" if own else "an Owner or another Manager who sees them")
            + " signs in."
        )
    return (
        "Private details open for you once "
        + ("a Manager or Owner" if own else "an Owner, or another Manager who sees them,")
        + " signs in."
    )
