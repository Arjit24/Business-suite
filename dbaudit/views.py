from django.core.paginator import Paginator
from django.db import connection
from django.shortcuts import render
from django.views.decorators.http import require_safe

from core.models import AuditEntry
from core.roles import Role, role_required
from dbaudit import install, matching
from dbaudit.models import Change

PAGE_SIZE = 50


@role_required(Role.OWNER)
@require_safe
def changes(request):
    """Owners read the database's own change log (Postgres only)."""
    context = {"enabled": install.is_ready(connection)}
    if context["enabled"]:
        found = Change.objects.all()
        table = request.GET.get("table", "")
        login = request.GET.get("login", "")
        only_unlogged = request.GET.get("unlogged") == "1"
        if table:
            found = found.filter(table_name=table)
        else:
            # The app's own log entries double the list; pick the table to see them.
            found = found.exclude(table_name=AuditEntry._meta.db_table)
        if login:
            found = found.filter(db_user=login)
        if only_unlogged:
            page = Paginator(matching.unlogged(found), PAGE_SIZE).get_page(request.GET.get("page"))
        else:
            page = Paginator(found, PAGE_SIZE).get_page(request.GET.get("page"))
            page.object_list = matching.annotate(page.object_list)
        query = request.GET.copy()
        query.pop("page", None)
        context.update(
            page=page,
            query=query.urlencode(),
            table=table,
            login=login,
            only_unlogged=only_unlogged,
            tables=sorted(install.orvel_tables()),
            logins=Change.objects.order_by("db_user").values_list("db_user", flat=True).distinct(),
            scan_limit=matching.SCAN_LIMIT,
        )
    return render(request, "dbaudit/changes.html", context)
