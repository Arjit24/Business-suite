from django import template

from modules.people import services

register = template.Library()


@register.simple_tag
def people_summary():
    return services.summary()
