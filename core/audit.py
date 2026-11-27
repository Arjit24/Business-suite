"""Write audit entries.

- Models that include the `Audited` mixin are logged automatically on create,
  update and delete (signals below).
- Sign-in, sign-out and failed sign-in are logged from Django's auth signals.
- Anything else (e.g. a role change, which is a many-to-many edit) calls
  `record()` directly.

The current user and IP address come from `AuditContextMiddleware`, which
stores the request in a context variable. Outside a request (management
commands, background jobs) the actor is empty, shown as "system".
"""

import json
from contextvars import ContextVar

from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.core.serializers.json import DjangoJSONEncoder
from django.db.models.fields.files import FieldFile
from django.db.models.signals import post_delete, post_save, pre_save
from django.dispatch import receiver

from core.models import Audited, AuditEntry

REDACTED = "***"
_SKIP_FIELDS = {"created_at", "updated_at"}

_current_request: ContextVar = ContextVar("suite_audit_request", default=None)


class AuditContextMiddleware:
    """Make the current request (user, IP) available to audit signals."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        token = _current_request.set(request)
        try:
            return self.get_response(request)
        finally:
            _current_request.reset(token)


def _actor_from(request, user=None):
    if user is None and request is not None:
        user = getattr(request, "user", None)
    if user is None or not getattr(user, "is_authenticated", False):
        return None, ""
    return user.pk, user.get_username()


def _ip_from(request):
    if request is None:
        return None
    return request.META.get("REMOTE_ADDR") or None


def _json_safe(value):
    return json.loads(json.dumps(value, cls=DjangoJSONEncoder))


def record(
    action,
    obj=None,
    *,
    changes=None,
    object_type="",
    object_id="",
    object_label="",
    request=None,
    user=None,
):
    """Write one audit entry. `obj` fills in the object fields when given."""
    request = request if request is not None else _current_request.get()
    actor_id, actor_label = _actor_from(request, user)
    if obj is not None:
        object_type = obj._meta.label_lower
        object_id = str(obj.pk)
        object_label = str(obj)
    return AuditEntry.objects.create(
        actor_id=actor_id,
        actor_label=actor_label,
        action=action,
        object_type=object_type,
        object_id=object_id,
        object_label=object_label[:255],
        changes=_json_safe(changes or {}),
        ip_address=_ip_from(request),
    )


# --- model changes ----------------------------------------------------------


def _audited_fields(instance):
    skip = _SKIP_FIELDS | set(instance.audit_exclude)
    return [f for f in instance._meta.concrete_fields if not f.primary_key and f.name not in skip]


def _value(field, instance):
    value = field.value_from_object(instance)
    if isinstance(value, FieldFile):  # files are logged by name
        return value.name or ""
    return value


def _snapshot(instance):
    return {f.name: _value(f, instance) for f in _audited_fields(instance)}


def _diff(instance, old, new):
    changes = {}
    for name, new_value in new.items():
        old_value = old.get(name) if old is not None else None
        if old is not None and old_value == new_value:
            continue
        if name in instance.audit_redact:
            changes[name] = [REDACTED if old is not None else None, REDACTED]
        else:
            changes[name] = [old_value, new_value]
    return changes


@receiver(pre_save, dispatch_uid="core.audit.pre_save")
def _remember_old_values(sender, instance, raw=False, **kwargs):
    if raw or not isinstance(instance, Audited) or instance._state.adding:
        return
    old = sender._base_manager.filter(pk=instance.pk).first()
    instance._audit_old = _snapshot(old) if old is not None else None


@receiver(post_save, dispatch_uid="core.audit.post_save")
def _log_save(sender, instance, created, raw=False, **kwargs):
    if raw or not isinstance(instance, Audited):
        return
    old = None if created else getattr(instance, "_audit_old", None)
    instance.__dict__.pop("_audit_old", None)
    changes = _diff(instance, old, _snapshot(instance))
    if not created and not changes:
        return  # saved without changing anything worth logging
    action = AuditEntry.Action.CREATE if created else AuditEntry.Action.UPDATE
    record(action, instance, changes=changes)


@receiver(post_delete, dispatch_uid="core.audit.post_delete")
def _log_delete(sender, instance, **kwargs):
    if not isinstance(instance, Audited):
        return
    before = _diff(instance, None, _snapshot(instance))
    changes = {name: [values[1], None] for name, values in before.items()}
    record(AuditEntry.Action.DELETE, instance, changes=changes)


# --- sign-in events ---------------------------------------------------------


@receiver(user_logged_in, dispatch_uid="core.audit.login")
def _log_login(sender, request, user, **kwargs):
    record(AuditEntry.Action.LOGIN, user, request=request, user=user)


@receiver(user_logged_out, dispatch_uid="core.audit.logout")
def _log_logout(sender, request, user, **kwargs):
    if user is not None:
        record(AuditEntry.Action.LOGOUT, user, request=request, user=user)


@receiver(user_login_failed, dispatch_uid="core.audit.login_failed")
def _log_login_failed(sender, credentials, request=None, **kwargs):
    # Django has already replaced the password with asterisks; store only the username.
    username = str((credentials or {}).get("username", ""))[:150]
    record(
        AuditEntry.Action.LOGIN_FAILED,
        object_type="core.user",
        object_label=username,
        request=request,
    )
