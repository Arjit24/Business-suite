from accounts import owner, pages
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
    # The Owner pages (accounts.owner).
    path("", owner.sign_in, name="owner_sign_in"),
    path("sign-out", owner.sign_out, name="owner_sign_out"),
    path("members", owner.members, name="owner_members"),
    path("members/<uuid:member_id>/role", owner.change_role, name="owner_role"),
    path("members/<uuid:member_id>/revoke", owner.revoke, name="owner_revoke"),
    path("members/<uuid:member_id>/reissue", owner.reissue, name="owner_reissue"),
    path("devices/<uuid:device_id>/remove", owner.remove_device, name="owner_remove_device"),
    path("close", owner.close, name="owner_close"),
    path("reset", owner.reset, name="owner_reset"),
    path("reset/password", owner.set_password, name="owner_set_password"),
    path("owner.js", owner.script, name="owner_script"),
]


def not_found(request, exception=None):
    if not request.path.startswith("/v1/"):
        return owner.page_not_found(request)
    return JsonResponse({"error": "not_found", "detail": "Not found."}, status=404)


def server_error(request):
    return JsonResponse({"error": "server_error", "detail": "Something went wrong."}, status=500)


handler404 = not_found
handler500 = server_error
