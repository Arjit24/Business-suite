from django.contrib.auth.decorators import login_not_required
from django.http import HttpRequest, HttpResponse
from django.views.decorators.http import require_safe


@login_not_required
@require_safe
def healthz(request: HttpRequest) -> HttpResponse:
    """Liveness check for Docker and monitoring. Public: listed in PUBLIC_URL_NAMES."""
    return HttpResponse("ok", content_type="text/plain")
