"""ASGI entry point. Defaults to the server settings."""

import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "suite.settings.server")

application = get_asgi_application()
