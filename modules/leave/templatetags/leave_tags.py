from django import template

from core.request_cache import cached
from modules.leave import services

register = template.Library()

TONES = {"pending": "amber", "approved": "green", "declined": "red", "cancelled": "grey"}


@register.simple_tag(takes_context=True)
def leave_summary(context):
    return services.summary(context["request"].user, days=_week())


@register.filter
def leave_tone(request) -> str:
    return TONES.get(getattr(request, "status", ""), "grey")


@register.filter
def days(value) -> str:
    """5 → "5 days", 0.5 → "½ day", 1.5 → "1½ days"."""
    return services.days_text(value)


@register.simple_tag
def leave_this_week():
    """Who's off on each working day of the next seven days (approved leave)."""
    return [d for d in _week() if d["working"] and d["off"]]


def _week():
    """The next seven days from off_by_day(): the stats and the widget share it."""
    from django.utils import timezone

    return cached("leave_week", lambda: services.off_by_day(timezone.localdate(), 7))
