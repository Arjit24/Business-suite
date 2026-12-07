from datetime import date, timedelta
from decimal import Decimal as D

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.models import User
from core.modules import enable
from core.roles import Role, assign_role
from core.templatetags.suite_ui import extra_rows
from modules.leave import services
from modules.leave.models import Holiday, LeaveRequest, LeaveSettings
from modules.leave.templatetags.leave_tags import days as days_filter
from modules.people.models import Employee

pytestmark = pytest.mark.django_db

MONDAY = date(2030, 1, 7)  # a Monday, far enough ahead to be cancellable
Status = LeaveRequest.Status


@pytest.fixture(autouse=True)
def modules_on():
    enable("people")
    enable("leave")


def person(name, role):
    user = User.objects.create_user(name)
    assign_role(user, role)
    return User.objects.get(pk=user.pk)


@pytest.fixture
def team():
    """Meera (Staff) runs the kitchen; Ravi reports to her; Kiran is a Manager."""
    meera = Employee.objects.create(name="Meera", user=person("meera", Role.STAFF))
    ravi = Employee.objects.create(name="Ravi", manager=meera, user=person("ravi", Role.STAFF))
    kiran = Employee.objects.create(name="Kiran", user=person("kiran", Role.MANAGER))
    return {"meera": meera, "ravi": ravi, "kiran": kiran}


def kind(name):
    return services.leave_types().get(name=name)


def ask(employee, start=MONDAY, end=None, name="Annual leave", **extra):
    return services.request_leave(
        employee.pk, kind(name), start, end or start, user=extra.pop("user", employee.user), **extra
    )


# --- counting days ----------------------------------------------------------------


def test_weekends_and_holidays_dont_count():
    assert services.count_days(MONDAY, MONDAY + timedelta(days=13)) == 10
    Holiday.objects.create(date=MONDAY + timedelta(days=2), name="Founders' day")
    assert services.count_days(MONDAY, MONDAY + timedelta(days=6)) == 4
    assert services.count_days(MONDAY, MONDAY, half_day=True) == D("0.5")
    cfg = LeaveSettings.get()
    cfg.working_days = "0,1,2,3,4,5"
    cfg.save()
    assert services.count_days(MONDAY, MONDAY + timedelta(days=6)) == 5  # Saturday too


def test_leave_year_can_start_in_april():
    cfg = LeaveSettings.get()
    cfg.year_starts = 4
    cfg.save()
    assert services.year_of(date(2030, 2, 1)) == (date(2029, 4, 1), date(2030, 3, 31))
    assert services.year_of(date(2030, 4, 1))[0] == date(2030, 4, 1)
    assert services.year_label(date(2029, 4, 1)) == "2029–30"
    assert services.year_label(date(2030, 1, 1)) == "2030"


def test_days_filter():
    assert [days_filter(v) for v in (D("5"), D("0.5"), D("1"), D("1.5"), D("0"))] == [
        "5 days",
        "½ day",
        "1 day",
        "1½ days",
        "0 days",
    ]


# --- asking and deciding ----------------------------------------------------------


def test_request_waits_and_the_manager_approves(team):
    ravi, meera = team["ravi"], team["meera"]
    leave = ask(ravi, end=MONDAY + timedelta(days=4))
    assert leave.status == Status.PENDING and leave.days == 5
    assert leave.employee_name == "Ravi"
    assert list(services.to_decide(meera.user)) == [leave]  # his manager in People
    assert not services.can_approve(ravi.user, leave)  # not his own
    services.decide(leave, meera.user, approve=True, note="Enjoy")
    balance = services.balance(ravi.pk, kind("Annual leave"), MONDAY)
    assert (balance["taken"], balance["left"]) == (5, 15)
    with pytest.raises(services.LeaveError):
        services.decide(leave, meera.user, approve=False)


def test_only_their_manager_or_approvers_decide(team):
    leave = ask(team["meera"])
    assert not services.can_approve(team["ravi"].user, leave)  # reports don't approve up
    assert services.can_approve(team["kiran"].user, leave)
    with pytest.raises(services.LeaveError):
        services.decide(leave, team["ravi"].user, approve=True)


def test_sick_leave_and_leave_recorded_by_approvers_need_no_approval(team):
    assert ask(team["ravi"], name="Sick leave").status == Status.APPROVED
    recorded = ask(team["ravi"], MONDAY + timedelta(days=7), user=team["kiran"].user)
    assert recorded.status == Status.APPROVED and recorded.decided_by == team["kiran"].user
    # An approver's own leave still waits for someone else.
    assert ask(team["kiran"]).status == Status.PENDING


def test_same_days_twice_and_all_days_off_are_refused(team):
    ask(team["ravi"], end=MONDAY + timedelta(days=2))
    with pytest.raises(services.LeaveError, match="already has leave"):
        ask(team["ravi"], MONDAY + timedelta(days=2), name="Unpaid leave")
    with pytest.raises(services.LeaveError, match="days off already"):
        ask(team["ravi"], MONDAY + timedelta(days=5), MONDAY + timedelta(days=6))


def test_allowance_is_enforced_and_can_be_adjusted(team):
    ravi = team["ravi"]
    annual = kind("Annual leave")
    ask(ravi, MONDAY, MONDAY + timedelta(days=25))  # 20 working days
    with pytest.raises(services.LeaveError, match="only 0 days left"):
        ask(ravi, MONDAY + timedelta(days=28))
    services.adjust(ravi.pk, annual, MONDAY, D("2"), "Carried over")
    assert ask(ravi, MONDAY + timedelta(days=28)).days == 1
    # Unpaid leave isn't counted at all.
    assert ask(ravi, MONDAY + timedelta(days=35), MONDAY + timedelta(days=60), name="Unpaid leave")


def test_leave_over_new_year_counts_in_each_year(team):
    ravi = team["ravi"]
    leave = ask(ravi, date(2030, 12, 30), date(2031, 1, 3), user=team["kiran"].user)
    assert leave.days == 5  # Mon 30 Dec to Fri 3 Jan
    annual = kind("Annual leave")
    assert services.balance(ravi.pk, annual, date(2030, 1, 1))["taken"] == 2
    assert services.balance(ravi.pk, annual, date(2031, 1, 1))["taken"] == 3


def test_balances_look_up_holidays_once_however_many_cross_new_year(team):
    Holiday.objects.create(date=date(2030, 12, 31), name="Year's end")
    year = date(2030, 1, 1)

    def queries():
        with CaptureQueriesContext(connection) as captured:
            table = services.balance_table(year)
        return len(captured), table

    ask(team["meera"], date(2030, 12, 30), date(2031, 1, 3), user=team["kiran"].user)
    one, _ = queries()
    for name in ("ravi", "kiran"):
        ask(team[name], date(2030, 12, 30), date(2031, 1, 3), user=team["kiran"].user)
    three, table = queries()
    assert three == one
    counted = {
        row["employee"].name: row["cells"][0]["taken"] + row["cells"][0]["waiting"]
        for row in table["rows"]
    }
    assert table["kinds"][0] == kind("Annual leave")
    assert counted == {"Meera": 1, "Ravi": 1, "Kiran": 1}  # Mon 30 Dec; the 31st is a holiday


def test_nobody_is_off_at_weekends(team):
    ask(team["ravi"], MONDAY - timedelta(days=3), MONDAY, user=team["kiran"].user)  # Fri to Mon
    week = services.off_by_day(MONDAY - timedelta(days=3), 4)
    assert [len(d["off"]) for d in week] == [1, 0, 0, 1]
    assert [d["working"] for d in week] == [True, False, False, True]


def test_cancelling(team):
    ravi = ask(team["ravi"])
    assert services.can_cancel(team["ravi"].user, ravi)
    assert not services.can_cancel(team["ravi"].user, ravi, day=MONDAY)  # it has started
    assert services.can_cancel(team["meera"].user, ravi)  # his manager still can
    services.cancel(ravi, team["ravi"].user)
    assert ravi.status == Status.CANCELLED
    with pytest.raises(services.LeaveError):
        services.cancel(ravi, team["meera"].user)


# --- pages ------------------------------------------------------------------------


def test_asking_through_the_page(client, team):
    client.force_login(team["ravi"].user)
    assert b"Annual leave" in client.get(reverse("leave:index")).content
    form = {"leave_type": kind("Annual leave").pk, "starts_on": MONDAY, "ends_on": MONDAY}
    # Staff can't ask for someone else's leave.
    client.post(reverse("leave:create"), {**form, "employee": team["meera"].pk})
    assert not LeaveRequest.objects.exists()
    response = client.post(reverse("leave:create"), {**form, "employee": team["ravi"].pk})
    leave = LeaveRequest.objects.get()
    assert response["Location"] == leave.get_absolute_url()
    client.force_login(team["meera"].user)
    assert b"Ravi" in client.get(reverse("leave:approvals")).content
    client.post(reverse("leave:decide", args=[leave.pk]), {"decision": "approve", "note": "ok"})
    leave.refresh_from_db()
    assert leave.status == Status.APPROVED and leave.decision_note == "ok"


def test_requests_are_private(client, team):
    leave = ask(team["meera"], name="Sick leave")
    client.force_login(team["ravi"].user)
    assert client.get(leave.get_absolute_url()).status_code == 404
    client.force_login(team["kiran"].user)
    assert client.get(leave.get_absolute_url()).status_code == 200


def test_whos_off_hides_the_kind_from_staff(client, team):
    # It's about "today", so make every day a working day: the test must not
    # depend on running on a weekday.
    cfg = LeaveSettings.get()
    cfg.working_days = "0,1,2,3,4,5,6"
    cfg.save()
    today = timezone.localdate()
    services.request_leave(
        team["meera"].pk, kind("Sick leave"), today, today, user=team["kiran"].user
    )
    client.force_login(team["ravi"].user)
    page = client.get(reverse("leave:team")).content
    assert b"Meera" in page and b"Sick leave" not in page
    client.force_login(team["kiran"].user)
    assert b"Sick leave" in client.get(reverse("leave:team")).content
    # Her People page says she's away, not why.
    [(label, value)] = extra_rows("people.employee", team["meera"])
    assert label == "Away" and "sick" not in value.lower()
    assert b"Off today" in client.get(reverse("dashboard_panels")).content


def test_balances_and_settings_are_for_managers(client, team):
    client.force_login(team["ravi"].user)
    assert client.get(reverse("leave:balances")).status_code == 403
    assert client.get(reverse("leave:settings")).status_code == 403
    client.force_login(team["kiran"].user)
    page = client.get(reverse("leave:balances"))
    assert b"Ravi" in page.content and b"20 days" in page.content
    client.post(
        reverse("leave:adjust") + "?year=2030-01-01",
        {
            "employee": team["ravi"].pk,
            "leave_type": kind("Annual leave").pk,
            "days": "1.5",
            "reason": "Carried over",
        },
    )
    assert services.balance(team["ravi"].pk, kind("Annual leave"), MONDAY)["total"] == D("21.5")
    client.post(
        reverse("leave:settings"), {"form": "settings", "days": [0, 1, 2, 3], "year_starts": 4}
    )
    cfg = LeaveSettings.get()
    assert cfg.weekdays == {0, 1, 2, 3} and cfg.year_starts == 4
    client.post(reverse("leave:settings"), {"form": "holiday", "date": MONDAY, "name": "Pongal"})
    assert Holiday.objects.filter(name="Pongal").exists()
