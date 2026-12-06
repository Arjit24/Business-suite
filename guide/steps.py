"""The getting-started guide: a short checklist on the dashboard of a new
business, in the order that makes sense (the business's details, the modules,
contacts, products, a first quote or invoice, the team).

Core adds its own steps here; each switched-on module adds its own through the
"guide.steps" hook (core.hooks.GuideStep), so the guide never reads a module's
tables. A step ticks itself off from the data (a contact exists, the profile
has an address), never from clicks. Each person sees only the steps they may
do; the guide leaves their dashboard once every step that isn't optional is
done, or when they hide it (guide.models.Dismissal). The Getting started page
(/guide/) always shows the whole list and brings the guide back.
"""

from dataclasses import dataclass

from django.urls import NoReverseMatch, reverse

from core import hooks
from core.hooks import GuideStep
from core.roles import Role, has_role

# Setup switches Contacts on by itself (core.views.SETUP_MODULES), so picking
# modules counts as done once anything else is on.
SETUP_MODULES = frozenset({"contacts"})


def _profile_done():
    from core.models import BusinessProfile

    profile = BusinessProfile.current()
    if profile is None:
        return False
    return bool(profile.currency and profile.address_line1)


def _modules_done():
    from core.modules import enabled_manifests

    return any(m.kind == "module" and m.key not in SETUP_MODULES for m in enabled_manifests())


def _team_done():
    from core.models import TeamInvite, User

    return User.objects.filter(is_active=True).count() > 1 or TeamInvite.objects.exists()


def core_steps() -> list[GuideStep]:
    return [
        GuideStep(
            key="core.profile",
            title="Check your business details",
            text="Your address, currency and how to reach you go on every quote and invoice.",
            url_name="business_profile",
            action="Open business profile",
            done=_profile_done,
            order=10,
            icon="building-2",
            permission=Role.OWNER,
        ),
        GuideStep(
            key="core.modules",
            title="Switch on what you need",
            text="Orders for quotes and invoices, Inventory for stock, Projects for time, "
            "and more. Each one adds its steps here.",
            url_name="module_settings",
            action="Choose modules",
            done=_modules_done,
            order=20,
            icon="layers",
            permission=Role.OWNER,
        ),
        GuideStep(
            key="core.team",
            title="Invite your team",
            text="Give each person their own sign-in and a role: Owner, Manager or Staff.",
            url_name="users",
            action="Add people",
            done=_team_done,
            order=90,
            icon="users",
            permission=Role.OWNER,
            optional=True,
        ),
    ]


@dataclass
class Step:
    """A GuideStep as one person sees it."""

    key: str
    title: str
    text: str
    url: str
    action: str
    icon: str
    done: bool
    optional: bool
    also: tuple = ()  # (label, url) or ()
    current: bool = False  # the first step not done yet


def _allowed(user, permission) -> bool:
    if not permission:
        return True
    if isinstance(permission, Role):
        return has_role(user, permission)
    return user.has_perm(permission)


def _url(name, args=()):
    try:
        return reverse(name, args=args)
    except NoReverseMatch:
        return ""


def steps_for(user) -> list[Step]:
    """Every step `user` may do, in order, with whether it is done."""
    if user is None or not user.is_authenticated:
        return []
    found = sorted([*core_steps(), *hooks.collect("guide.steps")], key=lambda s: s.order)
    steps = []
    for step in found:
        if not _allowed(user, step.permission):
            continue
        url = _url(step.url_name, step.url_args)
        if not url:
            continue
        also = ()
        if step.also:
            label, name, *args = step.also
            also_url = _url(name, args[0] if args else ())
            also = (label, also_url) if also_url else ()
        done = step.done() if callable(step.done) else step.done
        steps.append(
            Step(
                key=step.key,
                title=step.title,
                text=step.text,
                url=url,
                action=step.action,
                icon=step.icon,
                done=bool(done),
                optional=step.optional,
                also=also,
            )
        )
    for step in steps:
        if not step.done:
            step.current = True
            break
    return steps


def is_hidden(user) -> bool:
    from guide.models import Dismissal

    return Dismissal.objects.filter(user=user).exists()


def summary(steps) -> dict:
    return {
        "steps": steps,
        "done": sum(s.done for s in steps),
        "total": len(steps),
        "finished": all(s.done for s in steps if not s.optional),
    }


# In the session once the guide is finished: the modules that were on then.
# Each step is a query, so a business that is set up doesn't pay for them on
# every visit to the dashboard; switching a module on shows its steps again.
FINISHED_KEY = "guide_finished_for"


def guide_for(user, session=None) -> dict | None:
    """The guide for `user`'s dashboard, or None when there's nothing to show:
    they hid it, have no steps, or have done every step that isn't optional."""
    if user is None or not user.is_authenticated:
        return None
    from core.modules import enabled_keys

    on = sorted(enabled_keys())
    if session is not None and session.get(FINISHED_KEY) == on:
        return None
    if is_hidden(user):
        return None
    steps = steps_for(user)
    found = summary(steps)
    if steps and not found["finished"]:
        return found
    if session is not None:
        session[FINISHED_KEY] = on
    return None
