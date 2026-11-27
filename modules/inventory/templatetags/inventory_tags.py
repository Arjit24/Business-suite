from django import template

from modules.inventory import services

register = template.Library()


@register.simple_tag
def low_stock_count():
    return services.low_stock().count()


@register.simple_tag
def stock_summary():
    return services.stock_summary()


@register.simple_tag
def low_stock_list(limit=6):
    return list(services.low_stock()[:limit])
