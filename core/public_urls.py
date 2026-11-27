"""Find views that are reachable without signing in.

Django's LoginRequiredMiddleware requires login on every view unless the view
is marked @login_not_required. This module lists those marked views so a
system check can make sure each one is on settings.PUBLIC_URL_NAMES, and a view
can't quietly go public.
"""

from django.urls import URLPattern, URLResolver, get_resolver


def iter_patterns(patterns=None, namespace=""):
    """Yield (full_url_name, view_callback) for every named URL pattern."""
    if patterns is None:
        patterns = get_resolver().url_patterns
    for entry in patterns:
        if isinstance(entry, URLResolver):
            ns = entry.namespace
            child_ns = f"{namespace}{ns}:" if ns else namespace
            yield from iter_patterns(entry.url_patterns, child_ns)
        elif isinstance(entry, URLPattern) and entry.name:
            yield f"{namespace}{entry.name}", entry.callback


def is_public(view) -> bool:
    return getattr(view, "login_required", True) is False


def public_url_names() -> set[str]:
    return {name for name, view in iter_patterns() if is_public(view)}
