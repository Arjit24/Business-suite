import time

import pytest

from core import two_factor
from core.models import AuditEntry, BackupCode, BusinessProfile, User
from core.roles import Role, assign_role

pytestmark = pytest.mark.django_db
PASSWORD = "correct-horse-battery-staple"
RFC_SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # "12345678901234567890", RFC 6238 SHA1


@pytest.mark.parametrize(
    ("unix_time", "code"),
    [(59, "287082"), (1111111109, "081804"), (1234567890, "005924"), (2000000000, "279037")],
)
def test_codes_match_rfc_6238(unix_time, code):
    # RFC 6238 gives 8-digit codes; the last 6 digits are the 6-digit code.
    assert two_factor.code_at(RFC_SECRET, unix_time // 30) == code


def test_codes_allow_a_little_clock_drift():
    now = 1_000_000_000
    step = two_factor.current_step(now)
    assert two_factor.matching_step(RFC_SECRET, two_factor.code_at(RFC_SECRET, step - 1), now)
    assert (
        two_factor.matching_step(RFC_SECRET, two_factor.code_at(RFC_SECRET, step - 2), now) is None
    )
    assert two_factor.matching_step(RFC_SECRET, "12 34", now) is None


@pytest.fixture
def asha():
    user = User.objects.create_user("asha", password=PASSWORD)
    assign_role(user, Role.OWNER)
    BusinessProfile.objects.create(name="Asha Tea")
    return user


def turn_on(user):
    found = two_factor.start_setup(user)
    codes = two_factor.confirm_setup(
        user, two_factor.code_at(found.secret, two_factor.current_step())
    )
    found.refresh_from_db()
    found.last_step = 0  # let the tests use the current code again
    found.save()
    return found, codes


def current_code(found):
    return two_factor.code_at(found.secret, two_factor.current_step())


def test_setup_needs_a_right_code(asha):
    found = two_factor.start_setup(asha)
    assert two_factor.start_setup(asha) == found  # the same secret until it's confirmed
    assert two_factor.confirm_setup(asha, "000000") is None
    assert not two_factor.is_on(asha)
    codes = two_factor.confirm_setup(asha, current_code(found))
    assert two_factor.is_on(asha) and len(codes) == 10 and len(codes[0]) == 9
    assert all(not b.code_hash.startswith(codes[0][:4]) for b in BackupCode.objects.all())
    secret_entry = AuditEntry.objects.filter(object_type="core.twofactor").first()
    assert found.secret not in str(secret_entry.changes)  # redacted in the audit log


def test_a_code_works_once_and_backup_codes_once(asha):
    found, codes = turn_on(asha)
    code = current_code(found)
    assert two_factor.verify(asha, code)
    assert not two_factor.verify(asha, code)  # replayed
    assert two_factor.verify(asha, codes[0])
    assert not two_factor.verify(asha, codes[0])
    assert two_factor.backup_codes_left(asha) == 9


def test_sign_in_asks_for_the_code(client, asha):
    found, _ = turn_on(asha)
    response = client.post("/accounts/login/", {"username": "asha", "password": PASSWORD})
    assert response["Location"] == "/accounts/two-step/"
    assert client.get("/").status_code == 302  # not signed in yet
    response = client.post("/accounts/two-step/", {"code": "000000"})
    assert response.status_code == 200 and b"isn" in response.content
    response = client.post("/accounts/two-step/", {"code": current_code(found)})
    assert response["Location"] == "/"
    assert client.get("/").status_code == 200


def test_five_wrong_codes_lock_the_account_like_wrong_passwords(client, asha):
    found, _ = turn_on(asha)
    client.post("/accounts/login/", {"username": "asha", "password": PASSWORD})
    for _ in range(4):
        assert client.post("/accounts/two-step/", {"code": "000000"}).status_code == 200
    locked = client.post("/accounts/two-step/", {"code": "000000"})
    assert locked.status_code == 429  # django-axes' lockout page
    again = client.post("/accounts/login/", {"username": "asha", "password": PASSWORD})
    assert again.status_code == 429 and client.get("/").status_code == 302


def test_a_pending_sign_in_expires(client, asha, monkeypatch):
    found, _ = turn_on(asha)
    client.post("/accounts/login/", {"username": "asha", "password": PASSWORD})
    later = time.time() + two_factor.PENDING_SECONDS + 1
    monkeypatch.setattr(two_factor.time, "time", lambda: later)
    response = client.post("/accounts/two-step/", {"code": current_code(found)})
    assert response["Location"] == "/accounts/login/"


def test_security_page_turns_it_on(client, asha):
    client.force_login(asha)
    client.post("/settings/security/", {"action": "start"})
    found = two_factor.status(asha)
    page = client.get("/settings/security/").content.decode()
    assert "<svg" in page and found.secret[:4] in page
    response = client.post(
        "/settings/security/", {"action": "confirm", "code": current_code(found)}
    )
    assert two_factor.is_on(asha) and response.content.decode().count('class="mono"') == 10


def test_owner_can_require_it_for_everyone(client, asha):
    ravi = User.objects.create_user("ravi")
    assign_role(ravi, Role.STAFF)
    client.force_login(asha)
    response = client.post("/settings/security/", {"action": "require"}, follow=True)
    assert b"Turn it on for yourself first" in response.content
    turn_on(asha)
    client.post("/settings/security/", {"action": "require"})
    assert BusinessProfile.get().require_two_factor
    client.force_login(ravi)
    assert client.get("/")["Location"] == "/settings/security/?required=1"
    assert client.get("/settings/security/").status_code == 200


def test_wrong_codes_are_in_the_audit_log(client, asha):
    turn_on(asha)
    client.post("/accounts/login/", {"username": "asha", "password": PASSWORD})
    client.post("/accounts/two-step/", {"code": "000000"})
    assert AuditEntry.objects.filter(action="login_failed", object_label="asha").exists()
