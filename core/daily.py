"""Jobs that run once a day: modules answer the "daily.tasks" hook (making
recurring invoices, sending reminders…). The desktop app runs them while it's
open; servers run `python manage.py daily` from cron or a scheduler.

The date of the last run is kept in the data folder, so the jobs run once a
day however often this is called.
"""

import json
import logging
from pathlib import Path

from django.conf import settings
from django.utils import timezone

from core.hooks import collect

log = logging.getLogger(__name__)


def _state_path() -> Path:
    return Path(settings.SUITE_DAILY_STATE)


def last_run() -> str:
    try:
        return json.loads(_state_path().read_text(encoding="utf-8")).get("date", "")
    except (OSError, ValueError):
        return ""


def run(*, force: bool = False) -> list[str] | None:
    """Run today's jobs if they haven't run yet. Returns what was done, or
    None when they had already run today."""
    today = timezone.localdate().isoformat()
    if not force and last_run() == today:
        return None
    done = [str(line) for line in collect("daily.tasks")]
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"date": today, "done": done}), encoding="utf-8")
    for line in done:
        log.info("Daily: %s", line)
    return done
