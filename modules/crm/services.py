"""CRM logic: stages, deals, follow-ups, and turning a deal into a quote.

Contacts go through `contacts.services`; quotes through
`modules.orders.services`, and only when Orders is on.
"""

from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Q, QuerySet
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


def deals(*, query="", stage=None, owner=None, state="open") -> QuerySet:
    found = Deal.objects.select_related("stage", "contact", "owner")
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
