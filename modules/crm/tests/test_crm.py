from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from contacts import services as contacts
from core.models import User
from core.modules import disable, enable
from core.roles import Role, assign_role
from modules.crm import services
from modules.crm.models import Activity, Deal, Stage
from modules.orders.models import Document

pytestmark = pytest.mark.django_db
D = Decimal


@pytest.fixture(autouse=True)
def modules_on():
    enable("contacts")
    enable("crm")


@pytest.fixture
def lead():
    return contacts.create_contact(kind="company", name="Blue Cafe", is_lead=True)


@pytest.fixture
def deal(lead):
    return services.create_deal(title="Tea for 3 shops", contact=lead, value=D("1200"))


def stage(name):
    return services.stages().get(name=name)


def signed_in(client, role=Role.STAFF, name="asha"):
    user = User.objects.create_user(name)
    assign_role(user, role)
    client.force_login(user)
    return user


# --- services ---------------------------------------------------------------


def test_default_stages_created_once():
    names = list(services.stages().values_list("name", flat=True))
    assert names == ["New", "Qualified", "Proposal", "Negotiation", "Won", "Lost"]
    services.stages()
    assert Stage.objects.count() == 6


def test_new_deal_starts_in_first_open_stage(deal):
    assert deal.stage.name == "New" and deal.is_open
    assert deal.weighted_value == D("120.00")


def test_winning_closes_and_makes_a_customer(deal, lead):
    services.move_deal(deal, stage("Won"))
    deal.refresh_from_db()
    lead.refresh_from_db()
    assert deal.closed_on == timezone.localdate()
    assert (lead.is_customer, lead.is_lead) == (True, False)
    services.move_deal(deal, stage("Proposal"))  # reopened
    deal.refresh_from_db()
    assert deal.closed_on is None


def test_board_and_summary(deal, lead):
    lost = services.create_deal(title="Old", contact=lead, stage=stage("Lost"), value=D("50"))
    Deal.objects.filter(pk=lost.pk).update(closed_on=timezone.localdate() - timedelta(days=90))
    columns = {c["stage"].name: c for c in services.board()}
    assert [d.title for d in columns["New"]["deals"]] == ["Tea for 3 shops"]
    assert columns["Lost"]["deals"] == []  # closed too long ago
    assert services.pipeline_summary() == {"count": 1, "total": D("1200"), "weighted": D("120.00")}


def test_make_quote_needs_orders(deal):
    with pytest.raises(services.CrmError, match="Turn on Orders"):
        services.make_quote(deal)
    enable("orders")
    quote = services.make_quote(deal)
    assert quote["label"] == "Quote Q-0001" and quote["total"] == D("1200.00")
    document = Document.objects.get()
    assert (document.contact, document.lines.get().description) == (deal.contact, deal.title)
    deal.refresh_from_db()
    assert services.quote_for(deal)["url"] == document.get_absolute_url()
    with pytest.raises(services.CrmError, match="already"):
        services.make_quote(deal)
    disable("orders")
    assert services.quote_for(deal) is None


def test_follow_ups_and_due_summary(deal):
    asha = User.objects.create_user("asha")
    ravi = User.objects.create_user("ravi")
    now = timezone.now()
    services.create_activity(
        kind="call",
        subject="Call back",
        deal=deal,
        assigned_to=asha,
        due_at=now - timedelta(hours=2),
    )
    services.create_activity(
        kind="task", subject="Send samples", assigned_to=ravi, due_at=now + timedelta(days=3)
    )
    note = services.create_activity(kind="note", subject="Liked the Darjeeling", deal=deal)
    assert note.is_done and note.contact_id == deal.contact_id
    assert [a.subject for a in services.follow_ups(user=asha)] == ["Call back"]
    assert services.due_summary(asha) == {"due": 1, "overdue": 1}
    call = Activity.objects.get(subject="Call back")
    services.mark_done(call)
    assert services.due_summary(asha) == {"due": 0, "overdue": 0}


def test_add_lead_with_deal():
    contact, deal = services.add_lead(
        name="Ravi Kumar", email="ravi@example.com", deal_title="Monthly order", value=D("300")
    )
    assert contact.is_lead and deal.contact == contact
    assert [c.name for c in services.leads()] == ["Ravi Kumar"]


def test_contact_with_deal_cannot_be_deleted(client, deal, lead):
    signed_in(client, Role.OWNER, "owner")
    response = client.post(f"/contacts/{lead.pk}/delete/", follow=True)
    assert b"used elsewhere" in response.content


# --- pages ------------------------------------------------------------------


def test_staff_can_work_deals_but_not_stages(client, deal):
    signed_in(client)
    assert client.get("/crm/").status_code == 200
    assert client.get(deal.get_absolute_url()).status_code == 200
    assert client.get("/crm/deals/new/").status_code == 200
    assert client.get("/crm/stages/").status_code == 403
    assert client.post(f"/crm/deals/{deal.pk}/delete/").status_code == 403


def test_board_move_with_htmx(client, deal):
    signed_in(client)
    response = client.post(
        f"/crm/deals/{deal.pk}/move/", {"stage": stage("Proposal").pk}, HTTP_HX_REQUEST="true"
    )
    assert response.status_code == 200 and b"board-column" in response.content
    assert b"<html" not in response.content
    deal.refresh_from_db()
    assert deal.stage.name == "Proposal"


def test_move_without_js_redirects_back(client, deal):
    signed_in(client)
    response = client.post(
        f"/crm/deals/{deal.pk}/move/", {"stage": stage("Won").pk, "next": "/crm/board/"}
    )
    assert response["Location"] == "/crm/board/"
    response = client.post(
        f"/crm/deals/{deal.pk}/move/", {"stage": stage("New").pk, "next": "https://evil.example/"}
    )
    assert response["Location"] == deal.get_absolute_url()


def test_create_deal_page(client, lead):
    user = signed_in(client)
    response = client.post(
        "/crm/deals/new/",
        {
            "title": "Wedding order",
            "contact": lead.pk,
            "stage": stage("Qualified").pk,
            "value": "800",
            "owner": user.pk,
        },
    )
    deal = Deal.objects.get(title="Wedding order")
    assert response["Location"] == deal.get_absolute_url()
    assert deal.currency == ""  # no business currency set in this test


def test_log_activity_from_deal_page(client, deal):
    signed_in(client)
    response = client.post(
        "/crm/activities/new/",
        {
            "kind": "meeting",
            "subject": "Tasting",
            "deal": deal.pk,
            "due_at": (timezone.localtime() + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M"),
            "next": deal.get_absolute_url(),
        },
    )
    assert response["Location"] == deal.get_absolute_url()
    activity = Activity.objects.get(subject="Tasting")
    assert activity.contact_id == deal.contact_id
    client.post(f"/crm/activities/{activity.pk}/done/")
    activity.refresh_from_db()
    assert activity.is_done


def test_make_quote_page(client, deal):
    enable("orders")
    user = signed_in(client, Role.MANAGER, "manager")
    assert user.has_perm("orders.manage_orders")
    response = client.post(f"/crm/deals/{deal.pk}/quote/")
    quote = Document.objects.get()
    assert response["Location"] == quote.get_absolute_url()


def test_add_lead_page(client):
    signed_in(client)
    response = client.post(
        "/crm/leads/new/", {"name": "Mira", "kind": "person", "deal_title": "", "value": ""}
    )
    assert response["Location"] == "/crm/leads/"
    assert contacts.search_contacts("Mira", role="lead").exists()


def test_stage_pages(client, deal):
    signed_in(client, Role.MANAGER, "manager")
    client.post(
        "/crm/stages/new/",
        {"name": "Demo", "position": "2", "probability": "40", "outcome": "open"},
    )
    assert Stage.objects.filter(name="Demo").exists()
    client.post(f"/crm/stages/{deal.stage.pk}/delete/")  # has a deal: refused
    assert Stage.objects.filter(pk=deal.stage.pk).exists()


def test_dashboard_widget(client, deal):
    user = signed_in(client)
    services.create_activity(
        kind="call", subject="Ring", assigned_to=user, due_at=timezone.now() - timedelta(minutes=5)
    )
    content = client.get("/dashboard/panels/").content
    assert b'<span class="stat-value">1,200</span>' in content
    assert b'<span class="stat-value bad">1</span>' in content  # one follow-up, overdue


def test_funnel_counts_the_deals_that_reached_each_stage(lead):
    for title, name in [("a", "New"), ("b", "Proposal"), ("c", "Won"), ("d", "Lost")]:
        services.create_deal(title=title, contact=lead, stage=stage(name), value=D("100"))
    funnel = services.funnel(detail=True)
    steps = {s["name"]: s for s in funnel["steps"]}
    assert [s["name"] for s in funnel["steps"]] == [
        "New",
        "Qualified",
        "Proposal",
        "Negotiation",
        "Won",
    ]
    # Lost deals count only in the first step; later steps count deals there or further on.
    assert [s["count"] for s in funnel["steps"]] == [4, 2, 2, 1, 1]
    assert steps["New"]["value"] == D("400") and steps["Won"]["value"] == D("100")
    assert steps["Qualified"]["from_previous"] == 50 and steps["New"]["from_previous"] is None
    assert [s["percent"] for s in funnel["steps"]] == [100, 50, 50, 25, 25]
    # An even funnel: each step starts a little narrower than the one above ends.
    shapes = [s["shape"] for s in funnel["steps"]]
    assert shapes[0]["top"] == 50 and shapes[0]["lip"] is None and shapes[-1]["bottom"] == 8
    # Red at the first step to green at Won, with text that reads on each.
    assert shapes[0]["color"] == "#D63A2F" and shapes[-1]["color"] == "#22A05F"
    assert shapes[0]["ink"] == "#FFFFFF" and shapes[2]["ink"] == "#1A1D29"
    for above, below in zip(shapes, shapes[1:], strict=False):
        assert below["lip"] == above["bottom"] and below["top"] < above["bottom"]
        assert below["edge"] == pytest.approx((below["top"] + below["bottom"]) / 2, abs=0.01)
    assert steps["Proposal"]["here"] == 1 and steps["Qualified"]["here"] == 0
    assert funnel["win_rate"] == 50 and funnel["lost"]["count"] == 1
    assert funnel["average_won"] == D("100") and funnel["days_to_win"] == 0


def test_funnel_only_counts_deals_made_in_the_period(deal):
    today = timezone.localdate()
    assert services.funnel(today)["entered"] == 1
    assert services.funnel(today + timedelta(days=1))["entered"] == 0
    empty = services.funnel(today + timedelta(days=1))
    assert empty["win_rate"] is None and empty["steps"][0]["share"] == 0


def test_funnel_page(client, deal):
    lost = services.create_deal(title="Gone", contact=deal.contact, stage=stage("Lost"))
    lost.lost_reason = "Too dear"
    services.save_deal(lost)
    signed_in(client)
    page = client.get("/crm/funnel/").content.decode()
    assert "Sales funnel" in page and "Too dear" in page and 'class="funnel"' in page
    assert client.get("/crm/funnel/?period=all").status_code == 200
    assert client.get("/crm/funnel/?period=nonsense").status_code == 200  # falls back
    assert b"Sales funnel" in client.get("/dashboard/panels/").content


def test_funnel_steps_link_to_the_deals_they_count(client, lead):
    made = {}
    for title, name in [("a", "New"), ("b", "Proposal"), ("c", "Won"), ("d", "Lost")]:
        made[name] = services.create_deal(title=title, contact=lead, stage=stage(name))
    assert set(services.funnel_stage_ids(stage("New").pk)) >= {stage("Lost").pk}
    assert stage("Lost").pk not in services.funnel_stage_ids(stage("Qualified").pk)
    assert services.funnel_stage_ids("won") == [stage("Won").pk]
    assert services.funnel_stage_ids("nonsense") == []
    reached = services.deals(reached=stage("Qualified").pk, state="all")
    assert {d.title for d in reached} == {"b", "c"}  # matches the step's count of 2

    signed_in(client)
    page = client.get("/crm/funnel/").content.decode()
    assert f'href="/crm/deals/?reached={stage("Qualified").pk}&amp;made_from=' in page
    listing = client.get(f"/crm/deals/?reached={stage('Qualified').pk}").content.decode()
    assert "reached <strong>Qualified</strong>" in listing
    assert ">b</a>" in listing and ">c</a>" in listing and ">a</a>" not in listing
    today = timezone.localdate()
    later = (today + timedelta(days=1)).isoformat()
    empty = client.get(f"/crm/deals/?reached=won&made_from={later}").content.decode()
    assert "No deals here" in empty
    assert client.get("/crm/deals/?reached=won&made_from=bad").status_code == 200
