"""Reminders and keep in touch."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import delete, select

from app.core.storage import ContactStore
from app.db.tables import contacts_table, reminders_table
from app.schemas.activity import ContactRef
from app.schemas.contact import Contact
from app.schemas.reminders import DueList, KeepInTouch, Reminder, ReminderCreate, ReminderUpdate, ReminderView, next_at
from app.services.activity import ActivityError, ActivityNotFound, ActivityService
from app.services.dates import upcoming
from app.services.recurrence import RecurrenceError, next_after, normalize_rrule, zone

REMINDER_FIELDS = [c.name for c in reminders_table.columns]


class ReminderService:
    def __init__(self, store: ContactStore, activity: ActivityService, timezone: str = "UTC") -> None:
        self.store = store
        self.activity = activity
        self.tz = zone(timezone)

    # ------------------------------------------------------------------ storage

    def _save(self, reminder: Reminder) -> Reminder:
        with self.store._connect() as connection:
            self.store._upsert(connection, reminders_table, reminder.model_dump(include=set(REMINDER_FIELDS)), ["reminder_id"])
        return reminder

    def get(self, reminder_id: str) -> Reminder:
        with self.store.engine.connect() as connection:
            row = connection.execute(select(reminders_table).where(reminders_table.c.reminder_id == reminder_id)).mappings().first()
        if row is None:
            raise ActivityNotFound(f"No reminder {reminder_id}")
        return Reminder(**dict(row))

    def list(self, *, state: str = "open", contact_id: str | None = None, due_before: datetime | None = None, limit: int | None = None, offset: int = 0) -> list[Reminder]:
        """Open ones soonest first (snoozes counted); done ones most recently completed first.
        Reminders of contacts that are deleted (or merged away) or archived are left out
        of the open list, and so out of the Due panel, notifications, webhooks and the ICS feed."""
        r, c = reminders_table, contacts_table
        stmt = select(r)
        if state == "open":
            live = select(c.c.contact_id).where(c.c.retention_state == "active", c.c.archived_at.is_(None))
            stmt = stmt.where(r.c.completed_at.is_(None), (r.c.contact_id.is_(None)) | r.c.contact_id.in_(live))
        elif state == "done":
            stmt = stmt.where(r.c.completed_at.is_not(None)).order_by(r.c.completed_at.desc())
        if contact_id:
            stmt = stmt.where(r.c.contact_id == contact_id)
        with self.store.engine.connect() as connection:
            rows = [Reminder(**dict(row)) for row in connection.execute(stmt).mappings()]
        if state != "done":
            rows.sort(key=lambda x: (x.completed_at is not None, next_at(x), x.reminder_id))
        if due_before is not None:
            rows = [x for x in rows if x.completed_at is None and next_at(x) <= due_before]
        return rows[offset : offset + limit] if limit is not None else rows[offset:]

    def views(self, reminders: Iterable[Reminder], now: datetime | None = None) -> list[ReminderView]:
        now = now or datetime.now(UTC)
        items = list(reminders)
        found = self.store.get_many([x.contact_id for x in items if x.contact_id], children=False)
        refs = {cid: ContactRef(contact_id=cid, display_name=c.display_name, retention_state=c.retention_state) for cid, c in found.items()}
        return [ReminderView(**x.model_dump(), contact=refs.get(x.contact_id) if x.contact_id else None, next_at=next_at(x), overdue=x.completed_at is None and next_at(x) <= now) for x in items]

    # ------------------------------------------------------------------ writes

    def _contact(self, contact_id: str | None) -> str | None:
        if not contact_id:
            return None
        contact = self.activity.resolve(contact_id)
        if contact is None or contact.retention_state != "active":
            raise ActivityError(f"No contact {contact_id} (it may have been deleted)")
        return contact.contact_id

    def _rule(self, recurrence: str, rrule: str | None) -> str | None:
        if recurrence != "rrule":
            return None
        try:
            return normalize_rrule(rrule or "")
        except RecurrenceError as exc:
            raise ActivityError(str(exc)) from exc

    def create(self, data: ReminderCreate, *, created_by: str) -> Reminder:
        now = datetime.now(UTC)
        reminder = Reminder(
            contact_id=self._contact(data.contact_id),
            message=data.message.strip(),
            due_at=data.due_at,
            recurrence=data.recurrence,
            rrule=self._rule(data.recurrence, data.rrule),
            recur_from=data.recur_from,
            anchor_at=data.due_at,
            created_at=now,
            updated_at=now,
            created_by=created_by,
        )
        if not reminder.message:
            raise ActivityError("The reminder needs a message")
        return self._save(reminder)

    def update(self, reminder_id: str, patch: ReminderUpdate) -> Reminder:
        current = self.get(reminder_id)
        changes = patch.model_dump(include=patch.model_fields_set)
        for key in ("message", "due_at", "recurrence", "recur_from"):
            if key in changes and changes[key] is None:
                raise ActivityError(f"{key} can't be empty")
        if "message" in changes:
            changes["message"] = changes["message"].strip()
        if "contact_id" in changes:
            changes["contact_id"] = current.contact_id if changes["contact_id"] == current.contact_id else self._contact(changes["contact_id"])
        updated = current.model_copy(update=changes)
        if updated.recurrence != "rrule":
            updated.rrule = None
        elif "rrule" in changes or "recurrence" in changes:
            updated.rrule = self._rule("rrule", updated.rrule)
        if {"due_at", "recurrence", "rrule"} & set(changes):
            # A new time or repeat starts the schedule again from the due date, and reopens it.
            updated.anchor_at = updated.due_at
            updated.snoozed_until = None
            updated.last_notified_at = None
            updated.completed_at = None
        updated.updated_at = datetime.now(UTC)
        return self._save(updated)

    def delete(self, reminder_id: str) -> Reminder:
        reminder = self.get(reminder_id)
        with self.store._connect() as connection:
            connection.execute(delete(reminders_table).where(reminders_table.c.reminder_id == reminder_id))
        return reminder

    def complete(self, reminder_id: str, now: datetime | None = None) -> Reminder:
        """A one-off is done for good; a repeating one moves to its next occurrence."""
        now = now or datetime.now(UTC)
        reminder = self.get(reminder_id)
        if reminder.completed_at is not None:
            raise ActivityError("This reminder is already done")
        following = None
        if reminder.recurrence != "once":
            if reminder.recur_from == "completion":
                reminder.anchor_at = now
                following = next_after(reminder.recurrence, now, now, self.tz, reminder.rrule)
            else:
                following = next_after(reminder.recurrence, reminder.anchor_at, max(reminder.due_at, now), self.tz, reminder.rrule)
        if following is None:
            reminder.completed_at = now
        else:
            reminder.due_at = following
        reminder.last_completed_at = now
        reminder.snoozed_until = None
        reminder.last_notified_at = None
        reminder.updated_at = now
        return self._save(reminder)

    def snooze(self, reminder_id: str, until: datetime) -> Reminder:
        reminder = self.get(reminder_id)
        if reminder.completed_at is not None:
            raise ActivityError("This reminder is already done")
        reminder.snoozed_until = until
        reminder.last_notified_at = None
        reminder.updated_at = datetime.now(UTC)
        return self._save(reminder)

    # ------------------------------------------------------------------ keep in touch

    @staticmethod
    def keep_in_touch_view(contact_id: str, display_name: str | None, days: int | None, last: datetime | None, now: datetime) -> KeepInTouch:
        due = last + timedelta(days=days) if days and last else None
        overdue = bool(days) and (last is None or now > due)
        days_overdue = (now - due).days if overdue and due else None
        return KeepInTouch(contact_id=contact_id, display_name=display_name, keep_in_touch_days=days, last_interaction_at=last, due_at=due, overdue=overdue, days_overdue=days_overdue)

    def set_keep_in_touch(self, contact_id: str, days: int | None) -> KeepInTouch:
        contact = self.store.get(contact_id)
        if contact is None:
            raise ActivityNotFound(f"No contact {contact_id}")
        if contact.retention_state != "active":
            raise ActivityError("Only an active contact can have a keep-in-touch cadence")
        self.store.set_keep_in_touch(contact_id, days)
        return self.keep_in_touch_view(contact_id, contact.display_name, days, contact.last_interaction_at, datetime.now(UTC))

    def keep_in_touch_of(self, contact: Contact, now: datetime | None = None) -> KeepInTouch:
        return self.keep_in_touch_view(contact.contact_id, contact.display_name, contact.keep_in_touch_days, contact.last_interaction_at, now or datetime.now(UTC))

    def overdue_contacts(self, now: datetime | None = None) -> list[KeepInTouch]:
        """Contacts with a cadence you haven't kept: never in touch first, then most overdue."""
        now = now or datetime.now(UTC)
        views = [self.keep_in_touch_view(r["contact_id"], r["display_name"], r["keep_in_touch_days"], r["last_interaction_at"], now) for r in self.store.keep_in_touch_rows()]
        overdue = [v for v in views if v.overdue]
        return sorted(overdue, key=lambda v: (v.due_at is not None, v.due_at or now, (v.display_name or "").casefold()))

    # ------------------------------------------------------------------ due

    def due(self, *, until: datetime, today: date, days: int, now: datetime | None = None) -> DueList:
        """What needs you: reminders due by `until`, overdue keep-in-touch contacts, and the dates
        in [today, today + days)."""
        now = now or datetime.now(UTC)
        reminders = self.views(self.list(state="open", due_before=until), now)
        dates = upcoming(self.store.list_bare(), today, days).dates
        return DueList(reminders=reminders, overdue_contacts=self.overdue_contacts(now), dates=dates)
