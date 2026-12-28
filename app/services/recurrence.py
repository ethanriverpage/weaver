"""When a repeating reminder comes next.

The maths runs in local wall-clock time (WEAVER_TIMEZONE), so a weekly 9:00 reminder stays at
9:00 across a DST change, and each occurrence counts from the schedule's anchor, so a monthly one
on the 31st falls on the last day of shorter months and comes back to the 31st.
"""

from __future__ import annotations

from datetime import UTC, datetime, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dateutil.relativedelta import relativedelta
from dateutil.rrule import rrulestr

STEPS = {
    "weekly": relativedelta(weeks=1),
    "monthly": relativedelta(months=1),
    "quarterly": relativedelta(months=3),
    "six_months": relativedelta(months=6),
    "yearly": relativedelta(years=1),
}
MAX_STEPS = 100_000


class RecurrenceError(ValueError):
    pass


def zone(name: str) -> tzinfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return UTC


def normalize_rrule(rule: str) -> str:
    """An RRULE value without the "RRULE:" prefix, checked to parse. DTSTART comes from the
    reminder, so a rule may not carry its own."""
    text = rule.strip()
    if text.upper().startswith("RRULE:"):
        text = text[6:]
    text = text.upper()
    if not text or "DTSTART" in text or "\n" in text:
        raise RecurrenceError("Give one RRULE line, without DTSTART")
    try:
        rrulestr(text, dtstart=datetime(2000, 1, 1))
    except (ValueError, TypeError) as exc:
        raise RecurrenceError(f"Not a valid RRULE: {exc}") from exc
    return text


def _local(moment: datetime, tz: tzinfo) -> datetime:
    return moment.astimezone(tz).replace(tzinfo=None)


def _utc(naive_local: datetime, tz: tzinfo) -> datetime:
    return naive_local.replace(tzinfo=tz).astimezone(UTC)


def next_after(recurrence: str, anchor: datetime, after: datetime, tz: tzinfo, rrule: str | None = None) -> datetime | None:
    """The first occurrence of the schedule that starts at `anchor` strictly after `after`, or
    None when there is none (a one-off, or an RRULE that has run out)."""
    start = _local(anchor, tz)
    bound = _local(after, tz)
    if recurrence == "rrule":
        if not rrule:
            raise RecurrenceError("No rrule")
        found = rrulestr(rrule, dtstart=start).after(bound)
        return _utc(found, tz) if found else None
    step = STEPS.get(recurrence)
    if step is None:
        return None
    # Jump close first so a long-overdue daily-ish schedule doesn't loop for ages.
    k = 1
    if bound > start and recurrence == "weekly":
        k = max(1, (bound - start).days // 7)
    elif bound > start:
        months = (bound.year - start.year) * 12 + bound.month - start.month
        per = step.months + 12 * step.years
        k = max(1, months // per - 1)
    for _ in range(MAX_STEPS):
        candidate = start + step * k
        if candidate > bound:
            return _utc(candidate, tz)
        k += 1
    raise RecurrenceError("The schedule never passes that time")
