"""Calendars → interactions.

Two job types read meetings and log the ones with people you know as interactions:

- `microsoft_calendar` reads an Outlook calendar's `calendarView` over Graph (the account must be
  connected with `calendar=true`, which asks for `Calendars.Read`);
- `ics_calendar` reads any calendar's secret ICS address, kept encrypted on an `ics` account.

**Matching.** Attendee and organizer addresses are matched to contacts through their email
identifiers; identifiers marked shared never match, and your own addresses (the mailbox, plus the
job's `self_emails`) are ignored. A meeting with at least one matched contact becomes one
interaction (`kind="meeting"`) linked to all of them; anything else is left alone.

**Privacy.** Only the title, time and location are kept; the body only with `keep_body`. Meetings
marked private or confidential, all-day events and meetings with more than `max_attendees`
attendees are skipped by default.

**Re-runs.** The interaction's `source` is `calendar:<job_id>` and its `external_id` the event's
iCalendar UID (one per occurrence), so a re-run updates it instead of logging it twice. Each run
re-reads a recent window (`resync_days`; the first run reads `past_days`): a meeting in that window
that was cancelled, deleted, or no longer matches anyone is removed. A summary you wrote on a synced
interaction is kept when it updates.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from urllib.parse import quote

import httpx

from app.core.activity_store import ActivityStore
from app.core.identifiers import normalize_email
from app.core.storage import ContactStore
from app.schemas.activity import MAX_TEXT, Interaction
from app.schemas.contact import AccountConfig, SyncJob
from app.services.microsoft_auth import has_calendar
from app.services.sync.graph import GraphClient
from app.services.sync.job_types import ICSCalendarJobConfig, MicrosoftCalendarJobConfig, _CalendarConfig

logger = logging.getLogger("weaver.calendars")

SYNCED_STATE = "calendar_synced_at"
GRAPH_SELECT = "iCalUId,subject,start,end,location,attendees,organizer,isAllDay,sensitivity,isCancelled,bodyPreview"


class CalendarError(RuntimeError):
    """The calendar couldn't be read (the message is safe to show: no URL or token)."""


@dataclass
class CalendarEvent:
    uid: str
    start: datetime
    end: datetime | None = None
    title: str | None = None
    location: str | None = None
    emails: list[str] = field(default_factory=list)
    attendee_count: int = 0
    all_day: bool = False
    private: bool = False
    cancelled: bool = False
    body: str | None = None


@dataclass
class CalendarRunResult:
    seen: int = 0
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    removed: int = 0
    skipped: Counter = field(default_factory=Counter)

    def as_dict(self) -> dict:
        return {"seen": self.seen, "created": self.created, "updated": self.updated, "unchanged": self.unchanged, "removed": self.removed, "skipped": dict(self.skipped)}


def source_for(job: SyncJob) -> str:
    return f"calendar:{job.job_id}"


class CalendarSyncService:
    def __init__(self, store: ContactStore, activity: ActivityStore, *, graph_client: Callable[[AccountConfig], GraphClient], reveal: Callable[[AccountConfig], str | None], clock: Callable[[], datetime] | None = None) -> None:
        self.store = store
        self.activity = activity
        self.graph_client = graph_client
        self.reveal = reveal
        self.transport: httpx.BaseTransport | None = None  # tests swap in a mock for ICS fetches
        self.clock = clock or (lambda: datetime.now(UTC))

    # ------------------------------------------------------------------ the run

    def run_job(self, job: SyncJob, config: _CalendarConfig) -> CalendarRunResult:
        account = self.store.get_account(config.account_id)
        if account is None:
            raise CalendarError(f"Account not found: {config.account_id}")
        now = self.clock()
        back = config.resync_days if job.state.get(SYNCED_STATE) else config.past_days
        start, end = now - timedelta(days=back), now + timedelta(days=config.future_days)
        if isinstance(config, MicrosoftCalendarJobConfig):
            if account.provider != "microsoft":
                raise CalendarError("An Outlook calendar job needs a Microsoft account")
            if not has_calendar(account):
                raise CalendarError(f"{account.username} wasn't connected with calendar access: connect it again with calendar=true (Calendars.Read)")
            events = self._graph_events(account, config, start, end)
            own = {account.username}
        elif isinstance(config, ICSCalendarJobConfig):
            if account.provider != "ics":
                raise CalendarError("An ICS calendar job needs an `ics` account holding the calendar's address")
            events = self._ics_events(account, start, end)
            own = set()
        else:  # pragma: no cover - validate_job_config only allows the two
            raise CalendarError("Unknown calendar job")
        result = self._reconcile(job, config, events, start, end, {normalize_email(e) for e in [*own, *config.self_emails]} - {None})
        job.state = {**job.state, SYNCED_STATE: now.isoformat(), "last_result": result.as_dict()}
        logger.info("calendar_run job_id=%s seen=%d created=%d updated=%d removed=%d", job.job_id, result.seen, result.created, result.updated, result.removed)
        return result

    def _reconcile(self, job: SyncJob, config: _CalendarConfig, events: list[CalendarEvent], start: datetime, end: datetime, own: set[str]) -> CalendarRunResult:
        result = CalendarRunResult()
        source = source_for(job)
        kept: set[str] = set()
        for event in events:
            if not (start <= event.start <= end):
                continue
            result.seen += 1
            reason = self._skip_reason(config, event)
            contact_ids: list[str] = []
            if reason is None:
                emails = sorted({e for e in (normalize_email(x) for x in event.emails) if e and e not in own})
                matches = self.store.find_contacts_sharing_identifiers([("email", e) for e in emails]) if emails else {}
                contact_ids = sorted(matches)
                if not contact_ids:
                    reason = "no_known_contact"
            if reason is not None:
                result.skipped[reason] += 1
                continue
            kept.add(event.uid)
            existing = self.activity.find_interaction(source, event.uid)
            title = (event.title or "").strip()[:300] or None
            location = (event.location or "").strip()[:300] or None
            if existing is None:
                summary = (event.body or "").strip()[:MAX_TEXT] if config.keep_body else ""
                self.activity.save_interaction(Interaction(kind="meeting", title=title or "Meeting", summary=summary, location=location, occurred_at=event.start, ends_at=event.end, logged_by=job.name, source=source, external_id=event.uid, contact_ids=contact_ids))
                result.created += 1
                continue
            updated = existing.model_copy(update={"title": title or "Meeting", "location": location, "occurred_at": event.start, "ends_at": event.end, "contact_ids": contact_ids})
            if config.keep_body and event.body is not None:
                updated.summary = event.body.strip()[:MAX_TEXT]
            if updated.model_dump() == existing.model_dump():
                result.unchanged += 1
            else:
                self.activity.save_interaction(updated, previous_contact_ids=existing.contact_ids)
                result.updated += 1
        # In the window just read, a synced meeting that isn't kept any more (cancelled, deleted,
        # now private, nobody known left) goes.
        for interaction in self.activity.list_interactions(source=source, since=start, until=end + timedelta(seconds=1)):
            if interaction.external_id not in kept:
                self.activity.delete_interaction(interaction)
                result.removed += 1
        return result

    @staticmethod
    def _skip_reason(config: _CalendarConfig, event: CalendarEvent) -> str | None:
        if event.cancelled:
            return "cancelled"
        if event.private and config.skip_private:
            return "private"
        if event.all_day and config.skip_all_day:
            return "all_day"
        if config.max_attendees is not None and event.attendee_count > config.max_attendees:
            return "too_many_attendees"
        return None

    # ------------------------------------------------------------------ Outlook

    def _graph_events(self, account: AccountConfig, config: MicrosoftCalendarJobConfig, start: datetime, end: datetime) -> list[CalendarEvent]:
        base = f"/me/calendars/{quote(config.calendar_id, safe='')}/calendarView" if config.calendar_id else "/me/calendarView"
        url: str | None = f"{base}?startDateTime={_graph_time(start)}&endDateTime={_graph_time(end + timedelta(seconds=1))}&$select={GRAPH_SELECT}&$top=100&$orderby=start/dateTime"
        events: list[CalendarEvent] = []
        with self.graph_client(account) as client:
            while url:
                page = client.request("GET", url, headers={"Prefer": 'outlook.timezone="UTC"'}).json()
                events.extend(e for e in (_from_graph(item) for item in page.get("value") or []) if e is not None)
                url = page.get("@odata.nextLink")
        return events

    # ------------------------------------------------------------------ ICS

    def _ics_events(self, account: AccountConfig, start: datetime, end: datetime) -> list[CalendarEvent]:
        address = self.reveal(account)
        if not address:
            raise CalendarError(f"The ICS account {account.username} has no calendar address")
        if address.startswith("webcal://"):
            address = "https://" + address[len("webcal://"):]
        try:
            with httpx.Client(transport=self.transport, timeout=30, follow_redirects=True) as client:
                response = client.get(address, headers={"User-Agent": "Weaver-Calendar/1"})
        except httpx.HTTPError as exc:
            raise CalendarError(f"Couldn't fetch the calendar for {account.username}: {type(exc).__name__}") from None
        if response.status_code != 200:
            raise CalendarError(f"Couldn't fetch the calendar for {account.username}: HTTP {response.status_code}")
        return parse_ics(response.content, start, end)


def _graph_time(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S")


def _utc(text: str | None) -> datetime | None:
    if not text:
        return None
    parsed = datetime.fromisoformat(text[:26].rstrip("Z"))  # Graph sends 7 fractional digits
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _from_graph(item: dict) -> CalendarEvent | None:
    uid = item.get("iCalUId")
    start = _utc((item.get("start") or {}).get("dateTime"))
    if not uid or start is None:
        return None
    attendees = [((a.get("emailAddress") or {}).get("address") or "") for a in item.get("attendees") or []]
    organizer = ((item.get("organizer") or {}).get("emailAddress") or {}).get("address")
    return CalendarEvent(
        uid=uid,
        start=start,
        end=_utc((item.get("end") or {}).get("dateTime")),
        title=item.get("subject"),
        location=(item.get("location") or {}).get("displayName"),
        emails=[e for e in [*attendees, organizer] if e],
        attendee_count=len(attendees),
        all_day=bool(item.get("isAllDay")),
        private=item.get("sensitivity") in ("private", "confidential"),
        cancelled=bool(item.get("isCancelled")),
        body=item.get("bodyPreview"),
    )


def _ics_time(value) -> tuple[datetime, bool]:
    """A DTSTART/DTEND value as UTC, and whether it was a date (all day)."""
    if isinstance(value, datetime):
        return (value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)), False
    if isinstance(value, date):
        return datetime.combine(value, time(), UTC), True
    raise ValueError("not a date")


def _mail(value) -> str | None:
    text = str(value or "")
    return text[7:] if text.lower().startswith("mailto:") else (text if "@" in text else None)


def parse_ics(content: bytes, start: datetime, end: datetime) -> list[CalendarEvent]:
    """Events (repeats expanded) that start in [start, end]."""
    import icalendar
    import recurring_ical_events

    try:
        calendar = icalendar.Calendar.from_ical(content)
    except ValueError as exc:
        raise CalendarError("The calendar address didn't return an iCalendar file") from exc
    repeating = {str(c.get("UID")) for c in calendar.walk("VEVENT") if c.get("RRULE") or c.get("RECURRENCE-ID") or c.get("RDATE")}
    events: list[CalendarEvent] = []
    for component in recurring_ical_events.of(calendar).between(start, end + timedelta(seconds=1)):
        uid = str(component.get("UID") or "")
        try:
            begins, all_day = _ics_time(component.decoded("DTSTART"))
        except (KeyError, ValueError):
            continue
        if not uid:
            continue
        ends = None
        if component.get("DTEND") is not None:
            try:
                ends, _ = _ics_time(component.decoded("DTEND"))
            except (KeyError, ValueError):
                ends = None
        attendees = component.get("ATTENDEE") or []
        if not isinstance(attendees, list):
            attendees = [attendees]
        emails = [m for m in (_mail(a) for a in [*attendees, component.get("ORGANIZER")]) if m]
        events.append(CalendarEvent(
            uid=f"{uid}|{begins.isoformat()}" if uid in repeating else uid,
            start=begins,
            end=ends,
            title=str(component.get("SUMMARY")) if component.get("SUMMARY") else None,
            location=str(component.get("LOCATION")) if component.get("LOCATION") else None,
            emails=emails,
            attendee_count=len(attendees),
            all_day=all_day,
            private=str(component.get("CLASS") or "").upper() in ("PRIVATE", "CONFIDENTIAL"),
            cancelled=str(component.get("STATUS") or "").upper() == "CANCELLED",
            body=str(component.get("DESCRIPTION")) if component.get("DESCRIPTION") else None,
        ))
    return events
