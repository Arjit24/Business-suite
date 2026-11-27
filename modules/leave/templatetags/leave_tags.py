from django import template

from modules.leave import services

register = template.Library()

TONES = {"pending": "amber", "approved": "green", "declined": "red", "cancelled": "grey"}


@register.simple_tag(takes_context=True)
def leave_summary(context):
    return services.summary(context["request"].user)


@register.filter
def leave_tone(request) -> str:
    return TONES.get(getattr(request, "status", ""), "grey")


@register.filter
def days(value) -> str:
    """5 → "5 days", 0.5 → "½ day", 1.5 → "1½ days"."""
    return services.days_text(value)
