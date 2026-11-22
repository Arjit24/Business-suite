from django.http import HttpRequest, HttpResponse
from django.views.decorators.http import require_safe


@require_safe
def healthz(request: HttpRequest) -> HttpResponse:
    """Liveness check for Docker and monitoring. Public (allow-listed in step 5)."""
    return HttpResponse("ok", content_type="text/plain")
