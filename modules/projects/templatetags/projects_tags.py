from django import template

from modules.projects import services

register = template.Library()


@register.simple_tag(takes_context=True)
def projects_dashboard(context):
    """Numbers for the dashboard, worked out once per page."""
    request = context["request"]
    if not hasattr(request, "_projects_dashboard"):
        request._projects_dashboard = services.dashboard(request.user)
    return request._projects_dashboard
