from django import template

from modules.appointments import services

register = template.Library()

TONES = {
    "requested": "amber",
    "confirmed": "blue",
    "done": "green",
    "no_show": "red",
    "cancelled": "grey",
}


@register.simple_tag
def appointments_summary():
    return services.summary()


@register.filter
def status_tone(appointment) -> str:
    return TONES.get(getattr(appointment, "status", ""), "grey")


@register.simple_tag
def appointments_today():
    """Today's appointments (cancelled ones left out), in the business's timezone."""
    tz = services.business_tz()
    start, end = services.day_bounds(services.today(tz), tz)
    found = services.appointments(start=start, end=end).exclude(status=services.Status.CANCELLED)
    return {"tz": tz, "items": list(found[:8]), "more": max(0, found.count() - 8)}
