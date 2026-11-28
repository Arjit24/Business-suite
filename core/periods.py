"""Named date ranges for reports and dashboards: this month, last quarter, a
chosen pair of dates… Each is (first day, the day after the last, a label),
so a filter reads `date >= first and date < after`."""

from datetime import date, timedelta

from django.utils import timezone

PERIODS = [
    ("this_month", "This month"),
    ("last_month", "Last month"),
    ("this_quarter", "This quarter"),
    ("last_quarter", "Last quarter"),
    ("this_year", "This year"),
    ("last_year", "Last year"),
    ("custom", "Choose dates"),
]


def add_months(day: date, months: int) -> date:
    index = day.year * 12 + day.month - 1 + months
    return date(index // 12, index % 12 + 1, 1)


def period(key: str, start: str = "", end: str = "", today=None) -> tuple[date, date, str]:
    """(first day, day after the last, label) for a period key. "custom"
    takes ISO dates; `end` there is the last day, included."""
    today = today or timezone.localdate()
    month = today.replace(day=1)
    quarter = date(today.year, 3 * ((today.month - 1) // 3) + 1, 1)
    year = date(today.year, 1, 1)
    if key == "last_month":
        first, after = add_months(month, -1), month
    elif key == "this_quarter":
        first, after = quarter, add_months(quarter, 3)
    elif key == "last_quarter":
        first, after = add_months(quarter, -3), quarter
    elif key == "this_year":
        first, after = year, date(today.year + 1, 1, 1)
    elif key == "last_year":
        first, after = date(today.year - 1, 1, 1), year
    elif key == "custom":
        try:
            first, last = date.fromisoformat(start), date.fromisoformat(end)
        except ValueError:
            return period("this_month", today=today)
        if last < first:
            first, last = last, first
        return first, last + timedelta(days=1), f"{first:%d %b %Y} – {last:%d %b %Y}"
    else:
        first, after = month, add_months(month, 1)
    last = after - timedelta(days=1)
    return first, after, f"{first:%d %b %Y} – {last:%d %b %Y}"
