import json

import pytest
from django.db import transaction
from django.http import HttpResponse
from django.test import RequestFactory
from django.utils import timezone

from core.audit import REDACTED, AuditContextMiddleware, record
from core.models import AppendOnlyError, AuditEntry, User
from core.roles import Role, assign_role

pytestmark = pytest.mark.django_db

A = AuditEntry.Action
PASSWORD = "correct-horse-battery-staple"


def entries(action=None, **filters):
    qs = AuditEntry.objects.filter(**filters)
    return list(qs.filter(action=action) if action else qs)


def last(action):
    return AuditEntry.objects.filter(action=action).order_by("-created_at").first()


def as_request(user, fn, ip="10.1.2.3"):
    """Run fn inside a request made by `user`, through the audit middleware."""
    request = RequestFactory().post("/", REMOTE_ADDR=ip)
    request.user = user

    def view(req):
        fn()
        return HttpResponse()

    AuditContextMiddleware(view)(request)


# --- model changes ----------------------------------------------------------


def test_create_is_logged():
    user = User.objects.create_user("asha", password=PASSWORD, first_name="Asha")
    [entry] = entries(A.CREATE)
    assert (entry.object_type, entry.object_id) == ("core.user", str(user.pk))
    assert entry.object_label == "Asha"
    assert entry.changes["username"] == [None, "asha"]
    assert entry.changes["first_name"] == [None, "Asha"]
    assert entry.changes["password"] == [None, REDACTED]
    assert not {"created_at", "updated_at", "last_login", "id"} & entry.changes.keys()


def test_update_logs_only_changed_fields():
    user = User.objects.create_user("asha")
    user.first_name = "Asha"
    user.email = "asha@example.com"
    user.save()
    [entry] = entries(A.UPDATE)
    assert entry.changes == {"first_name": ["", "Asha"], "email": ["", "asha@example.com"]}


def test_save_without_changes_logs_nothing():
    user = User.objects.create_user("asha")
    user.save()
    assert entries(A.UPDATE) == []


def test_last_login_update_alone_logs_nothing():
    user = User.objects.create_user("asha")
    user.last_login = timezone.now()
    user.save(update_fields=["last_login"])
    assert entries(A.UPDATE) == []


def test_password_never_stored():
    user = User.objects.create_user("asha", password=PASSWORD)
    user.set_password("another-long-passphrase")
    user.save()
    [entry] = entries(A.UPDATE)
    assert entry.changes == {"password": [REDACTED, REDACTED]}
    everything = json.dumps(list(AuditEntry.objects.values("changes")))
    assert user.password not in everything
    assert PASSWORD not in everything


def test_delete_is_logged_and_survives_the_user():
    user = User.objects.create_user("asha", first_name="Asha")
    pk = str(user.pk)
    user.delete()
    [entry] = entries(A.DELETE)
    assert entry.object_id == pk
    assert entry.changes["username"] == ["asha", None]
    assert len(entries(object_id=pk)) == 2  # create + delete, still there


def test_entry_rolled_back_with_the_change():
    with pytest.raises(RuntimeError), transaction.atomic():
        User.objects.create_user("asha")
        raise RuntimeError
    assert entries() == []


# --- who and where ----------------------------------------------------------


def test_actor_and_ip_recorded_inside_a_request():
    owner = User.objects.create_user("owner")
    as_request(owner, lambda: User.objects.create_user("ravi"))
    entry = last(A.CREATE)
    assert entry.object_label == "ravi"
    assert (entry.actor_id, entry.actor_label) == (owner.pk, "owner")
    assert entry.ip_address == "10.1.2.3"


def test_actor_empty_outside_a_request():
    owner = User.objects.create_user("owner")
    as_request(owner, lambda: None)  # context must be reset afterwards
    User.objects.create_user("ravi")
    entry = last(A.CREATE)
    assert (entry.actor_id, entry.actor_label, entry.ip_address) == (None, "", None)
    assert str(entry) == "system created ravi"


def test_record_directly():
    user = User.objects.create_user("asha")
    entry = record(A.UPDATE, user, changes={"note": [None, "hello"]}, user=user)
    assert (entry.actor_label, entry.object_type, entry.changes) == (
        "asha",
        "core.user",
        {"note": [None, "hello"]},
    )


# --- append-only ------------------------------------------------------------


@pytest.fixture
def entry():
    User.objects.create_user("asha")
    return AuditEntry.objects.get()


def test_entry_cannot_be_changed(entry):
    entry.object_label = "tampered"
    with pytest.raises(AppendOnlyError):
        entry.save()


def test_entry_cannot_be_deleted(entry):
    with pytest.raises(AppendOnlyError):
        entry.delete()


def test_bulk_update_and_delete_blocked(entry):
    with pytest.raises(AppendOnlyError):
        AuditEntry.objects.update(object_label="tampered")
    with pytest.raises(AppendOnlyError):
        AuditEntry.objects.filter(pk=entry.pk).delete()
    assert AuditEntry.objects.get(pk=entry.pk).object_label == "asha"


def test_admin_is_read_only(client, entry):
    client.force_login(User.objects.create_superuser("root"))
    base = "/admin/core/auditentry/"
    assert client.get(base).status_code == 200
    assert client.get(f"{base}{entry.pk}/change/").status_code == 200  # view only
    assert client.get(f"{base}add/").status_code == 403
    assert client.post(f"{base}{entry.pk}/change/", {"object_label": "x"}).status_code == 403
    assert client.post(f"{base}{entry.pk}/delete/", {"post": "yes"}).status_code == 403
    assert AuditEntry.objects.filter(pk=entry.pk).exists()


# --- sign-in events ---------------------------------------------------------


@pytest.fixture
def asha():
    return User.objects.create_user("asha", password=PASSWORD)


def test_sign_in_logged(client, asha):
    client.post("/accounts/login/", {"username": "ASHA", "password": PASSWORD})
    entry = last(A.LOGIN)
    assert (entry.actor_id, entry.actor_label, entry.object_id) == (asha.pk, "asha", str(asha.pk))
    assert entry.ip_address == "127.0.0.1"


def test_failed_sign_in_logged_without_password(client, asha):
    client.post("/accounts/login/", {"username": "asha", "password": "guess-123"})
    entry = last(A.LOGIN_FAILED)
    assert (entry.actor_id, entry.object_label) == (None, "asha")
    assert "guess-123" not in json.dumps(list(AuditEntry.objects.values()), default=str)


def test_sign_out_logged(client, asha):
    client.force_login(asha)
    client.post("/accounts/logout/")
    entry = last(A.LOGOUT)
    assert (entry.actor_label, entry.object_id) == ("asha", str(asha.pk))


# --- roles ------------------------------------------------------------------


def test_role_changes_logged(asha):
    assign_role(asha, Role.MANAGER)
    assign_role(asha, Role.MANAGER)  # no change, no entry
    assign_role(asha, Role.STAFF)
    assign_role(asha, None)
    roles = [e.changes["role"] for e in entries(A.UPDATE) if "role" in e.changes]
    assert sorted(roles, key=str) == sorted(
        [[None, "Manager"], ["Manager", "Staff"], ["Staff", None]], key=str
    )
