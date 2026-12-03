from django import template
from django.db import connection
from django.urls import reverse
from django.utils.html import format_html

from dbaudit import install

register = template.Library()


@register.simple_tag(takes_context=True)
def database_changes_link(context):
    """A link to the database's change log, for Owners where there is one."""
    if not context.get("is_owner") or not install.is_ready(connection):
        return ""
    return format_html(
        '<p><a href="{}">Database changes</a>: what the database itself recorded, '
        "with the login that made each change.</p>",
        reverse("db_changes"),
    )
