"""CRM logic: stages, deals, follow-ups, and turning a deal into a quote.

Contacts go through `contacts.services`; quotes through
`modules.orders.services`, and only when Orders is on.
"""

from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Q, QuerySet, Sum
from django.utils import timezone

from contacts import services as contacts
from core import modules
from core.models import BusinessProfile
from modules.crm.models import ZERO, Activity, Deal, Stage

Outcome = Stage.Outcome
DEFAULT_STAGES = [
    ("New", 10, Outcome.OPEN),
    ("Qualified", 25, Outcome.OPEN),
    ("Proposal", 50, Outcome.OPEN),
    ("Negotiation", 75, Outcome.OPEN),
    ("Won", 100, Outcome.WON),
    ("Lost", 0, Outcome.LOST),
]
RECENTLY_CLOSED_DAYS = 30


class CrmError(ValueError):
    """Something can't be done; the message says why."""


# --- stages -----------------------------------------------------------------


def stages() -> QuerySet:
    """All stages, creating the usual set the first time."""
    found = Stage.objects.all()
    if found:  # one query, and the stages are kept for whoever iterates them
        return found
    with transaction.atomic():
        for position, (name, probability, outcome) in enumerate(DEFAULT_STAGES):
            Stage.objects.get_or_create(
                name=name,
                defaults={"position": position, "probability": probability, "outcome": outcome},
            )
    return Stage.objects.all()


def first_stage() -> Stage:
    return stages().filter(outcome=Outcome.OPEN).first() or stages().first()


def stage_in_use(stage) -> bool:
    return stage.deals.exists()


# --- deals ------------------------------------------------------------------


def _close(deal, stage):
    if stage.is_closed:
        deal.closed_on = deal.closed_on or timezone.localdate()
        if stage.outcome == Outcome.WON:
            contact = contacts.get_contact(deal.contact_id)
            if contact and (not contact.is_customer or contact.is_lead):
                contacts.update_contact(contact, is_customer=True, is_lead=False)
    else:
        deal.closed_on = None
        deal.lost_reason = ""


@transaction.atomic
def create_deal(*, title, contact, stage=None, value=ZERO, owner=None, **fields) -> Deal:
    stage = stage or first_stage()
    deal = Deal(
        title=title,
        contact=contact,
        stage=stage,
        value=value or ZERO,
        owner=owner,
        currency=BusinessProfile.get().currency,
        **fields,
    )
    _close(deal, stage)
    deal.full_clean()
    deal.save()
    return deal


@transaction.atomic
def save_deal(deal: Deal) -> Deal:
    """Save after editing; closes or reopens it to match its stage."""
    _close(deal, deal.stage)
    deal.full_clean()
    deal.save()
    return deal


@transaction.atomic
def move_deal(deal: Deal, stage: Stage) -> Deal:
    if deal.stage_id == stage.pk:
        return deal
    deal.stage = stage
    return save_deal(deal)


def deals(
    *,
    query="",
    stage=None,
    owner=None,
    state="open",
    reached=None,
    made_from=None,
    made_before=None,
) -> QuerySet:
    """`reached`: a stage's id or "won", for the deals a funnel step counts;
    `made_from`/`made_before`: the days they were made, the second excluded."""
    found = Deal.objects.select_related("stage", "contact", "owner")
    if reached is not None:
        found = found.filter(stage__in=funnel_stage_ids(reached))
    if made_from:
        found = found.filter(created_at__date__gte=made_from)
    if made_before:
        found = found.filter(created_at__date__lt=made_before)
    if state == "open":
        found = found.filter(stage__outcome=Outcome.OPEN)
    elif state in (Outcome.WON, Outcome.LOST):
        found = found.filter(stage__outcome=state)
    if stage is not None:
        found = found.filter(stage=stage)
    if owner is not None:
        found = found.filter(owner=owner)
    query = query.strip()
    if query:
        found = found.filter(Q(title__icontains=query) | Q(contact__name__icontains=query))
    return found


def board() -> list[dict]:
    """Columns for the pipeline board: open deals, and deals closed lately."""
    since = timezone.localdate() - timedelta(days=RECENTLY_CLOSED_DAYS)
    shown = Deal.objects.filter(Q(stage__outcome=Outcome.OPEN) | Q(closed_on__gte=since))
    by_stage = {}
    for deal in shown.select_related("contact", "owner"):  # every column in one query
        by_stage.setdefault(deal.stage_id, []).append(deal)
    columns = []
    for stage in stages():
        found = by_stage.get(stage.pk, [])
        for deal in found:
            deal.stage = stage
        columns.append(
            {
                "stage": stage,
                "deals": found,
                "total": _cents(sum((d.value for d in found), ZERO)),
            }
        )
    return columns


def pipeline_summary() -> dict:
    open_deals = list(Deal.objects.filter(stage__outcome=Outcome.OPEN).select_related("stage"))
    total = sum((d.value for d in open_deals), ZERO)
    weighted = sum((d.weighted_value for d in open_deals), ZERO)
    return {"count": len(open_deals), "total": _cents(total), "weighted": _cents(weighted)}


def _cents(value) -> Decimal:
    return Decimal(value).quantize(Decimal("0.01"))


def funnel_stage_ids(reached) -> list:
    """The stages whose deals a funnel step counts: for an open stage, it and
    the open stages after it, the won stages and, for the first, the lost
    ones; for "won", the won stages. Nothing for an unknown stage."""
    every = list(stages())
    won = [s.pk for s in every if s.outcome == Outcome.WON]
    if str(reached) == "won":
        return won
    opens = [s for s in every if s.outcome == Outcome.OPEN]
    for i, stage in enumerate(opens):
        if str(stage.pk) == str(reached):
            lost = [s.pk for s in every if s.outcome == Outcome.LOST] if i == 0 else []
            return [s.pk for s in opens[i:]] + won + lost
    return []


def _funnel_shapes(count: int) -> list[dict]:
    """Half-widths (in % of the funnel's width) for `count` steps drawn as a
    funnel of even trapezoids: each step's top and bottom, the darker lip
    above it (from the step before's bottom to its top), and the middle of its
    right edge, where its caption starts. The shape is the same whatever the
    numbers; the numbers are written on it."""
    lip_share, end = 0.18, 8.0
    shrink = (50 - end) / (count + lip_share * (count - 1)) if count else 0
    shapes, top = [], 50.0
    for i in range(count):
        if i:
            top -= shrink * lip_share
        bottom = top - shrink
        shapes.append(
            {
                "lip": round(top + shrink * lip_share, 2) if i else None,
                "top": round(top, 2),
                "bottom": round(bottom, 2),
                "edge": round((top + bottom) / 2, 2),
            }
        )
        top = bottom
    return shapes


# Red at the first step through orange, amber and lime to green at Won.
FUNNEL_STOPS = ("#D63A2F", "#E8692A", "#E9A21E", "#8DB534", "#22A05F")


def _funnel_colour(t: float) -> tuple[str, str]:
    """The colour `t` of the way (0 to 1) along FUNNEL_STOPS, and the text
    colour that reads on it (dark on the light middle, white elsewhere)."""
    stops = [tuple(int(c[i : i + 2], 16) for i in (1, 3, 5)) for c in FUNNEL_STOPS]
    place = min(max(t, 0), 1) * (len(stops) - 1)
    i = min(int(place), len(stops) - 2)
    a, b, part = stops[i], stops[i + 1], place - i
    rgb = [round(x + (y - x) * part) for x, y in zip(a, b, strict=True)]
    lum = sum(w * (c / 255) ** 2.2 for w, c in zip((0.2126, 0.7152, 0.0722), rgb, strict=True))
    return "#{:02X}{:02X}{:02X}".format(*rgb), "#1A1D29" if lum > 0.3 else "#FFFFFF"


def funnel(first=None, after=None, *, detail=False) -> dict:
    """How far the deals made from `first` up to, not including, `after` got.

    Each open stage counts the deals that reached it: the ones there now, in a
    later open stage, or won (stages run in order). Lost deals count only in
    the first step, since nothing records where they stopped. `detail` adds
    the days a won deal took and the commonest reasons for losing.
    """
    found = Deal.objects.all()
    if first:
        found = found.filter(created_at__date__gte=first)
    if after:
        found = found.filter(created_at__date__lt=after)
    per_stage = {
        row["stage_id"]: (row["n"], row["v"] or ZERO)
        for row in found.values("stage_id").annotate(n=Count("pk"), v=Sum("value"))
    }
    every = list(stages())
    opens = [s for s in every if s.outcome == Outcome.OPEN]

    def total(stage_ids):
        return (
            sum(per_stage.get(i, (0, ZERO))[0] for i in stage_ids),
            sum((per_stage.get(i, (0, ZERO))[1] for i in stage_ids), ZERO),
        )

    won = total([s.pk for s in every if s.outcome == Outcome.WON])
    lost = total([s.pk for s in every if s.outcome == Outcome.LOST])
    steps = []
    for i, stage in enumerate(opens):
        count, value = total([s.pk for s in opens[i:]])
        count, value = count + won[0], value + won[1]
        if i == 0:
            count, value = count + lost[0], value + lost[1]
        steps.append(
            {
                "key": str(stage.pk),
                "name": stage.name,
                "stage": stage,
                "count": count,
                "value": _cents(value),
                "here": per_stage.get(stage.pk, (0, ZERO))[0],
            }
        )
    steps.append(
        {
            "key": "won",
            "name": "Won",
            "stage": None,
            "count": won[0],
            "value": _cents(won[1]),
            "here": won[0],
        }
    )
    top = steps[0]["count"] if steps else 0
    for i, step in enumerate(steps):
        before = steps[i - 1]["count"] if i else None
        step["share"] = 100 * step["count"] / top if top else 0
        step["percent"] = round(step["share"])
        step["from_previous"] = round(100 * step["count"] / before) if before else None
    for i, (step, shape) in enumerate(zip(steps, _funnel_shapes(len(steps)), strict=True)):
        step["shape"] = shape
        shape["color"], shape["ink"] = _funnel_colour(i / (len(steps) - 1) if len(steps) > 1 else 1)
    closed = won[0] + lost[0]
    result = {
        "steps": steps,
        "first": first,
        "after": after,
        "entered": top,
        "won": {"count": won[0], "value": _cents(won[1])},
        "lost": {"count": lost[0], "value": _cents(lost[1])},
        "win_rate": round(100 * won[0] / closed) if closed else None,
        "average_won": _cents(won[1] / won[0]) if won[0] else None,
    }
    if detail:
        won_ids = [s.pk for s in every if s.outcome == Outcome.WON]
        days = [
            (closed_on - timezone.localtime(created).date()).days
            for created, closed_on in found.filter(
                stage__in=won_ids, closed_on__isnull=False
            ).values_list("created_at", "closed_on")
        ]
        result["days_to_win"] = round(sum(days) / len(days)) if days else None
        result["lost_reasons"] = list(
            found.filter(stage__outcome=Outcome.LOST)
            .exclude(lost_reason="")
            .values("lost_reason")
            .annotate(count=Count("pk"))
            .order_by("-count", "lost_reason")[:5]
        )
    return result


# --- quotes -----------------------------------------------------------------


def orders_on() -> bool:
    return modules.is_enabled("orders")


def quote_for(deal: Deal) -> dict | None:
    if not deal.quote_id or not orders_on():
        return None
    from modules.orders import services as orders

    return orders.summary(deal.quote_id)


@transaction.atomic
def make_quote(deal: Deal, *, user=None) -> dict:
    """Make a draft quote in Orders for this deal, one line for its value."""
    if not orders_on():
        raise CrmError("Turn on Orders to make quotes.")
    if quote_for(deal):
        raise CrmError("This deal already has a quote.")
    from modules.orders import services as orders

    try:
        quote = orders.create_quote(
            deal.contact_id,
            [{"description": deal.title, "quantity": Decimal("1"), "unit_price": deal.value}],
            user=user,
            notes=deal.notes,
        )
    except orders.OrderError as error:
        raise CrmError(str(error)) from error
    deal.quote_id = quote.pk
    deal.save()
    return orders.summary(quote.pk)


# --- activities -------------------------------------------------------------


def create_activity(**fields) -> Activity:
    activity = Activity(**fields)
    if activity.deal_id and not activity.contact_id:
        activity.contact_id = activity.deal.contact_id
    if activity.kind == Activity.Kind.NOTE and not activity.done_at:
        activity.done_at = timezone.now()  # a note is a record, not a to-do
    try:
        activity.full_clean()
    except ValidationError as error:
        raise CrmError("; ".join(error.messages)) from error
    activity.save()
    return activity


def mark_done(activity: Activity, done=True) -> Activity:
    activity.done_at = timezone.now() if done else None
    activity.save()
    return activity


def follow_ups(*, user=None, include_done=False) -> QuerySet:
    found = Activity.objects.select_related("deal", "contact", "assigned_to")
    if not include_done:
        found = found.filter(done_at__isnull=True)
    if user is not None:
        found = found.filter(Q(assigned_to=user) | Q(assigned_to__isnull=True))
    return found.order_by("due_at", "created_at")


def due_summary(user) -> dict:
    """Open follow-ups for this user due today or earlier."""
    now = timezone.localtime()
    end_of_today = now.replace(hour=23, minute=59, second=59, microsecond=0)
    mine = follow_ups(user=user).filter(due_at__isnull=False)
    return mine.aggregate(
        due=Count("pk", filter=Q(due_at__lte=end_of_today)),
        overdue=Count("pk", filter=Q(due_at__lt=now)),
    )


# --- leads ------------------------------------------------------------------


def leads(query="") -> QuerySet:
    return contacts.search_contacts(query, role="lead")


@transaction.atomic
def add_lead(*, name, kind="person", email="", phone="", deal_title="", value=None, owner=None):
    contact = contacts.create_contact(kind=kind, name=name, email=email, phone=phone, is_lead=True)
    deal = None
    if deal_title:
        deal = create_deal(title=deal_title, contact=contact, value=value or ZERO, owner=owner)
    return contact, deal
