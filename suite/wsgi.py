"""WSGI entry point. Defaults to the server settings."""

import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "suite.settings.server")

application = get_wsgi_application()
