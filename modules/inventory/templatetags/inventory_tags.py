from django import template

from modules.inventory import services

register = template.Library()


@register.simple_tag
def low_stock_count():
    return services.low_stock().count()
