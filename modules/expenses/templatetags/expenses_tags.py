from django import template

from modules.expenses import services

register = template.Library()


@register.simple_tag(takes_context=True)
def expenses_summary(context):
    request = context["request"]
    mine = None if request.user.has_perm("expenses.view_expenses") else request.user
    return services.summary(user=mine)
