"""Upcoming dates and the ICS feed: birthdays, anniversaries and other dates of active contacts.

Event values are canonical (`YYYY-MM-DD`, or `--MM-DD` with `omit_year`). Rules:
- **Feb 29** falls on Feb 28 in years that aren't leap years (and the feed recurs on the last day
  of February, so calendar apps do the same).
- **Years**: with a known year, a birthday says the age being turned and other dates the number
  of years; with no year there's no count.
- **Other calendars** (Apple's Chinese or Hebrew birthdays) aren't converted: they're listed apart
  as "not converted" rather than placed on a wrong day, and left out of the feed.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal

from app.schemas.base import Schema
from app.schemas.contact import Contact, Event
from app.services.profile_fields import is_deceased

KINDS = ("birthday", "anniversary", "custom")
MAX_DAYS = 366


class UpcomingDate(Schema):
    contact_id: str
    display_name: str | None = None
    kind: str
    label: str | None = None
    value: str  # the stored value (YYYY-MM-DD or --MM-DD)
    date: date  # the next occurrence on or after `today`
    days_until: int
    years: int | None = None  # the age being turned (birthdays) or years since (other dates); None without a year


class UnconvertedDate(Schema):
    contact_id: str
    display_name: str | None = None
    kind: str
    label: str | None = None
    value: str
    calendar: str | None = None
    reason: Literal["other_calendar", "unreadable"]


class UpcomingDates(Schema):
    start: date
    end: date
    dates: list[UpcomingDate]
    not_converted: list[UnconvertedDate]


@dataclass(frozen=True, slots=True)
class ParsedDate:
    month: int
    day: int
    year: int | None


def parse_event(event: Event) -> ParsedDate | None:
    """The month, day and (if known) year of a Gregorian event; None if it isn't one."""
    if event.calendar and event.calendar.lower() not in ("gregorian", "gregory"):
        return None
    value = (event.value or "").strip()
    try:
        if value.startswith("--"):
            parsed = date.fromisoformat(f"2000-{value[2:7]}")
            return ParsedDate(parsed.month, parsed.day, None)
        parsed = date.fromisoformat(value[:10])
        return ParsedDate(parsed.month, parsed.day, None if event.omit_year else parsed.year)
    except ValueError:
        return None


def occurrence(parsed: ParsedDate, year: int) -> date:
    """The date in `year` (Feb 29 → Feb 28 in a common year)."""
    if parsed.month == 2 and parsed.day == 29:
        try:
            return date(year, 2, 29)
        except ValueError:
            return date(year, 2, 28)
    return date(year, parsed.month, parsed.day)


def next_occurrence(parsed: ParsedDate, today: date) -> date:
    this_year = occurrence(parsed, today.year)
    return this_year if this_year >= today else occurrence(parsed, today.year + 1)


def _kind(event: Event) -> str:
    return event.kind if event.kind in KINDS else "custom"


def upcoming(contacts: Iterable[Contact], today: date, days: int, *, tag: str | None = None) -> UpcomingDates:
    """Every date of these contacts that falls in [today, today + days), soonest first."""
    end = today + timedelta(days=days)
    found: list[UpcomingDate] = []
    unconverted: list[UnconvertedDate] = []
    for contact in _tagged(_living(contacts), tag):
        for event in contact.events:
            parsed = parse_event(event)
            if parsed is None:
                other = bool(event.calendar) and event.calendar.lower() not in ("gregorian", "gregory")
                unconverted.append(UnconvertedDate(contact_id=contact.contact_id, display_name=contact.display_name, kind=event.kind, label=event.label, value=event.value, calendar=event.calendar, reason="other_calendar" if other else "unreadable"))
                continue
            when = next_occurrence(parsed, today)
            if when >= end:
                continue
            years = when.year - parsed.year if parsed.year is not None and when.year >= parsed.year else None
            found.append(UpcomingDate(contact_id=contact.contact_id, display_name=contact.display_name, kind=_kind(event), label=event.label, value=event.value, date=when, days_until=(when - today).days, years=years))
    found.sort(key=lambda d: (d.date, (d.display_name or "").casefold(), d.kind))
    unconverted.sort(key=lambda d: ((d.display_name or "").casefold(), d.kind))
    return UpcomingDates(start=today, end=end, dates=found, not_converted=unconverted)


def _living(contacts: Iterable[Contact]) -> Iterable[Contact]:
    """Dates of people who have died or who are archived aren't upcoming."""
    return (c for c in contacts if not is_deceased(c) and c.archived_at is None)


def _tagged(contacts: Iterable[Contact], tag: str | None) -> Iterable[Contact]:
    if not tag:
        return contacts
    wanted = tag.casefold()
    return (c for c in contacts if wanted in {t.casefold() for t in c.tags})


# ---------------------------------------------------------------------- ICS (RFC 5545)


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r\n", "\\n").replace("\n", "\\n")


def _fold(line: str) -> str:
    """Lines longer than 75 octets continue on the next line after CRLF + space."""
    data = line.encode()
    if len(data) <= 75:
        return line
    parts, start, limit = [], 0, 75
    while start < len(data):
        end = min(start + limit, len(data))
        while end < len(data) and (data[end] & 0xC0) == 0x80:  # don't split a UTF-8 character
            end -= 1
        parts.append(data[start:end].decode())
        start, limit = end, 74
    return "\r\n ".join(parts)


def event_uid(contact: Contact, event: Event) -> str:
    """Stable while the date's kind, label and value are: editing anything else keeps the UID."""
    digest = hashlib.sha256(f"{event.kind}|{event.label or ''}|{event.value}".encode()).hexdigest()[:12]
    return f"{contact.contact_id}-{digest}@weaver"


def _summary(contact: Contact, event: Event) -> str:
    name = contact.display_name or "Someone"
    kind = _kind(event)
    if kind == "birthday":
        return f"{name}'s birthday"
    if kind == "anniversary":
        return f"{name}: {event.label or 'anniversary'}" if event.label and event.label.lower() != "anniversary" else f"{name}'s anniversary"
    return f"{name}: {event.label or 'date'}"


def render_ics(contacts: Iterable[Contact], *, name: str, base_url: str, tag: str | None = None, now: datetime, reminders: Iterable[tuple[Any, Contact | None]] = ()) -> str:
    """A calendar with one yearly all-day event per Gregorian date, and one event per open
    reminder at its due time (or the end of its snooze). `reminders` are (Reminder, its
    contact or None) pairs; a tag feed carries only those whose contact has the tag."""
    contacts = list(contacts)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Weaver//Contact dates//EN", "CALSCALE:GREGORIAN", "METHOD:PUBLISH", f"X-WR-CALNAME:{_escape(name)}", "REFRESH-INTERVAL;VALUE=DURATION:PT12H", "X-PUBLISHED-TTL:PT12H"]
    for contact in sorted(_tagged(_living(contacts), tag), key=lambda c: c.contact_id):
        for event in contact.events:
            parsed = parse_event(event)
            if parsed is None:
                continue
            leap_day = parsed.month == 2 and parsed.day == 29
            start = date(parsed.year if parsed.year and parsed.year >= 1600 else 2000, parsed.month, parsed.day) if not leap_day or (parsed.year or 2000) % 4 == 0 else date(2000, 2, 29)
            rule = "FREQ=YEARLY;BYMONTH=2;BYMONTHDAY=-1" if leap_day else "FREQ=YEARLY"
            description = [(f"Born {parsed.year}" if _kind(event) == "birthday" else f"Since {parsed.year}") if parsed.year else "", f"{base_url.rstrip('/')}/console/contacts/{contact.contact_id}"]
            lines += [
                "BEGIN:VEVENT",
                f"UID:{event_uid(contact, event)}",
                f"DTSTAMP:{stamp}",
                f"DTSTART;VALUE=DATE:{start.strftime('%Y%m%d')}",
                f"DTEND;VALUE=DATE:{(start + timedelta(days=1)).strftime('%Y%m%d')}",
                f"RRULE:{rule}",
                f"SUMMARY:{_escape(_summary(contact, event))}",
                f"DESCRIPTION:{_escape(chr(10).join(d for d in description if d))}",
                f"CATEGORIES:{_kind(event).upper()}",
                "TRANSP:TRANSPARENT",
                "END:VEVENT",
            ]
    for reminder, contact in sorted(reminders, key=lambda pair: pair[0].reminder_id):
        if tag and (contact is None or not any(t.casefold() == tag.casefold() for t in contact.tags)):
            continue
        start = max(reminder.due_at, reminder.snoozed_until) if reminder.snoozed_until else reminder.due_at
        summary = f"{reminder.message} ({contact.display_name})" if contact and contact.display_name else reminder.message
        link = f"{base_url.rstrip('/')}/console/contacts/{contact.contact_id}" if contact else f"{base_url.rstrip('/')}/console/reminders"
        lines += [
            "BEGIN:VEVENT",
            f"UID:reminder-{reminder.reminder_id}@weaver",
            f"DTSTAMP:{stamp}",
            f"DTSTART:{start.astimezone(UTC).strftime('%Y%m%dT%H%M%SZ')}",
            "DURATION:PT15M",
            f"SUMMARY:{_escape(summary)}",
            f"DESCRIPTION:{_escape(link)}",
            "CATEGORIES:REMINDER",
            "TRANSP:TRANSPARENT",
            "BEGIN:VALARM",
            "ACTION:DISPLAY",
            f"DESCRIPTION:{_escape(reminder.message)}",
            "TRIGGER:PT0S",
            "END:VALARM",
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold(line) for line in lines) + "\r\n"
