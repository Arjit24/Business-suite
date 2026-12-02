"""Answers worth reading once per request, not once per use.

In team mode every query is a round trip to the business's database, and the
same few facts (the business profile, which modules are on) are asked for by
middleware, the sidebar, templates and services on every page. `cached(key,
compute)` keeps the answer for the rest of the request.

Outside a request (management commands, daily jobs, tests that call
functions directly) nothing is kept, so callers always see fresh data. Saving
a BusinessProfile or ModuleState drops what was kept, so a page that changes
them and then reads them sees the change.
"""

from contextvars import ContextVar

from django.core.signals import request_finished, request_started
from django.db.models.signals import post_delete, post_save

_store: ContextVar[dict | None] = ContextVar("suite_request_cache", default=None)

_MISSING = object()


def cached(key: str, compute):
    """`compute()`, kept for the rest of this request under `key`."""
    store = _store.get()
    if store is None:
        return compute()
    value = store.get(key, _MISSING)
    if value is _MISSING:
        value = store[key] = compute()
    return value


def forget(*keys: str) -> None:
    """Drop the kept answers for `keys` (all of them when none are given)."""
    store = _store.get()
    if store is None:
        return
    if keys:
        for key in keys:
            store.pop(key, None)
    else:
        store.clear()


def _start(**kwargs):
    _store.set({})


def _finish(**kwargs):
    _store.set(None)


def _changed(sender, **kwargs):
    from core.models import BusinessProfile, ModuleState

    if sender is BusinessProfile:
        forget("business_profile")
    elif sender is ModuleState:
        forget("enabled_modules")


request_started.connect(_start, dispatch_uid="core.request_cache.start")
request_finished.connect(_finish, dispatch_uid="core.request_cache.finish")
post_save.connect(_changed, dispatch_uid="core.request_cache.saved")
post_delete.connect(_changed, dispatch_uid="core.request_cache.deleted")
