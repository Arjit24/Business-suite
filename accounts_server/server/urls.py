from accounts import pages
from django.db import connection
from django.http import HttpResponse, JsonResponse
from django.urls import include, path
from django.views.decorators.cache import never_cache


@never_cache
def healthz(request):
    """For uptime checks and the container's health check: the database answers."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
    return HttpResponse("ok", content_type="text/plain")


urlpatterns = [
    path("v1/", include("accounts.urls")),
    path("new", pages.new_account, name="new_account"),  # the app's setup page links here
    path("healthz", healthz, name="healthz"),
]


def not_found(request, exception=None):
    return JsonResponse({"error": "not_found", "detail": "Not found."}, status=404)


def server_error(request):
    return JsonResponse({"error": "server_error", "detail": "Something went wrong."}, status=500)


handler404 = not_found
handler500 = server_error
