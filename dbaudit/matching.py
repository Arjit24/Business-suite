"""Match database changes with the app's own audit entries.

The app writes its `core.AuditEntry` in the same database transaction as the
change, and that insert is itself in the change log, so a change and its
entry share a transaction id. A change with no entry of the same record and
action in its transaction was made outside the app (or by a part of the app
that doesn't log, such as the last-emailed time or a backup restore).
"""

from django.apps import apps

from core.models import Audited, AuditEntry
from dbaudit.models import Change

ACTIONS = {"insert": "create", "update": "update", "delete": "delete"}

MATCHED = "matched"  # the app logged it
MISSING = "missing"  # no app entry: someone may have used SQL
QUIET = "quiet"  # only fields the app doesn't log (timestamps, totals)
UNTRACKED = "untracked"  # a table the app's log doesn't cover

SCAN_LIMIT = 5000  # how far back "only unlogged changes" looks


def _models_by_table() -> dict:
    return {m._meta.db_table: m for m in apps.get_models(include_auto_created=True)}


def _quiet_columns(model) -> set[str]:
    names = {"created_at", "updated_at", *model.audit_exclude}
    return {f.column for f in model._meta.concrete_fields if f.name in names}


def _logged(changes) -> set[tuple]:
    """(transaction id, object type, object id, action) of the app's entries."""
    transactions = {c.transaction_id for c in changes}
    if not transactions:
        return set()
    entry_tx = dict(
        Change.objects.filter(
            table_name=AuditEntry._meta.db_table,
            action=Change.Action.INSERT,
            transaction_id__in=transactions,
        ).values_list("row_id", "transaction_id")
    )
    entries = AuditEntry.objects.filter(pk__in=list(entry_tx)).values_list(
        "pk", "object_type", "object_id", "action"
    )
    return {(entry_tx[str(pk)], kind, oid, action) for pk, kind, oid, action in entries}


def annotate(changes) -> list[Change]:
    """Set `.app_log` (one of the states above) and `.what` on each change."""
    changes = list(changes)
    models = _models_by_table()
    logged = _logged(changes)
    for change in changes:
        model = models.get(change.table_name)
        change.what = str(model._meta.verbose_name).capitalize() if model else change.table_name
        if model is None or not issubclass(model, Audited):
            change.app_log = UNTRACKED
        elif change.action == Change.Action.UPDATE and set(change.changed_columns) <= (
            _quiet_columns(model)
        ):
            change.app_log = QUIET
        elif (
            change.transaction_id,
            model._meta.label_lower,
            change.row_id,
            ACTIONS[change.action],
        ) in logged:
            change.app_log = MATCHED
        else:
            change.app_log = MISSING
    return changes


def unlogged(queryset, limit=SCAN_LIMIT) -> list[Change]:
    """The latest changes (up to `limit` looked at) with no app entry."""
    return [c for c in annotate(queryset[:limit]) if c.app_log == MISSING]
