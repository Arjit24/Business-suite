from django.contrib.auth.decorators import permission_required
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.http import require_safe

from core.exports import csv_response
from modules.reports import services


def _period(request):
    key = request.GET.get("period", "this_month")
    first, after, label = services.period(
        key, request.GET.get("start", ""), request.GET.get("end", "")
    )
    return key, first, after, label


@permission_required("reports.view_reports", raise_exception=True)
@require_safe
def index(request):
    key, first, after, label = _period(request)
    data = services.build(first, after)
    biggest = max((m["total"] for m in data.get("sales", {}).get("months", [])), default=0)
    query = request.GET.copy()
    query.pop("section", None)
    return render(
        request,
        "reports/index.html",
        {
            "data": data,
            "period": key,
            "periods": services.PERIODS,
            "label": label,
            "start": first,
            "last": after - services.timedelta(days=1),
            "month_max": biggest,
            "query": query.urlencode(),
        },
    )


@permission_required("reports.view_reports", raise_exception=True)
@require_safe
def export(request, section):
    _key, first, after, _label = _period(request)
    columns, rows = services.csv_rows(section, services.build(first, after))
    if not columns:
        raise Http404
    return csv_response(f"report-{section}-{first:%Y%m%d}-{after:%Y%m%d}.csv", columns, rows)
