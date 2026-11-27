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
