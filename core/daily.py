"""Jobs that run once a day: modules answer the "daily.tasks" hook (making
recurring invoices, sending reminders…). The desktop app runs them while it's
open; servers run `python manage.py daily` from cron or a scheduler.

They run once a day however often this is called. A single-computer install
(SQLite) keeps the date of the last run in the data folder. When the database
is shared by several installs (team mode, Postgres), the last run is kept in
the database (`core.models.JobRun`) and checked under a database lock
(`core.dblock`), so the jobs run once per business, not once per computer.
"""

import json
import logging
from pathlib import Path

from django.conf import settings
from django.utils import timezone

from core import dblock
from core.hooks import collect

log = logging.getLogger(__name__)
JOB = "daily"


def _state_path() -> Path:
    return Path(settings.SUITE_DAILY_STATE)


def last_run() -> str:
    """The date the jobs last ran ("YYYY-MM-DD"), or ""."""
    if dblock.shared():
        from core.models import JobRun

        ran_at = JobRun.last(JOB)
        return timezone.localdate(ran_at).isoformat() if ran_at else ""
    try:
        return json.loads(_state_path().read_text(encoding="utf-8")).get("date", "")
    except (OSError, ValueError):
        return ""


def _do() -> list[str]:
    done = [str(line) for line in collect("daily.tasks")]
    for line in done:
        log.info("Daily: %s", line)
    return done


def run(*, force: bool = False) -> list[str] | None:
    """Run today's jobs if they haven't run yet. Returns what was done, or
    None when they had already run today (or another install is running them
    right now)."""
    today = timezone.localdate().isoformat()
    if dblock.shared():
        from core.models import JobRun

        with dblock.held(JOB) as got:
            if not got or (not force and last_run() == today):
                return None
            done = _do()
            JobRun.record(JOB, done)
            return done
    if not force and last_run() == today:
        return None
    done = _do()
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"date": today, "done": done}), encoding="utf-8")
    return done
