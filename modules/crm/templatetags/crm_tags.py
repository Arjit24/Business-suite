from django import template

from modules.crm import services

register = template.Library()


@register.simple_tag(takes_context=True)
def crm_summary(context):
    user = context["request"].user
    return {**services.pipeline_summary(), **services.due_summary(user)}


@register.simple_tag
def pipeline_by_stage():
    """Open stages with their deal count and value, for the dashboard chart."""
    columns = [c for c in services.board() if not c["stage"].is_closed]
    top = max((c["total"] for c in columns), default=0)
    return {"columns": columns, "max": top}
