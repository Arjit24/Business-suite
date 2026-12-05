from accounts import pages
from django.http import JsonResponse
from django.urls import include, path

urlpatterns = [
    path("v1/", include("accounts.urls")),
    path("new", pages.new_account, name="new_account"),  # the app's setup page links here
]


def not_found(request, exception=None):
    return JsonResponse({"error": "not_found", "detail": "Not found."}, status=404)


def server_error(request):
    return JsonResponse({"error": "server_error", "detail": "Something went wrong."}, status=500)


handler404 = not_found
handler500 = server_error
