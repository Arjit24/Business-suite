from django import template

from core.request_cache import cached
from modules.reports import services

register = template.Library()


@register.simple_tag
def business_overview():
    # The dashboard's tiles and its chart both use these: work them out once.
    return cached("business_overview", services.overview)
