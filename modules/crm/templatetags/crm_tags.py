from django import template
from django.utils import timezone

from core.periods import add_months
from modules.crm import services

register = template.Library()


@register.simple_tag(takes_context=True)
def crm_summary(context):
    user = context["request"].user
    return {**services.pipeline_summary(), **services.due_summary(user)}


@register.simple_tag
def deal_funnel():
    """The funnel of deals made in the last 12 months, for the dashboard."""
    first = add_months(timezone.localdate().replace(day=1), -11)
    return services.funnel(first)
