from django import template

from modules.crm import services

register = template.Library()


@register.simple_tag(takes_context=True)
def crm_summary(context):
    user = context["request"].user
    return {**services.pipeline_summary(), **services.due_summary(user)}
