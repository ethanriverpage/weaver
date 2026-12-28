"""Reminders and keep in touch. Weaver-only CRM state: never synced to devices."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4

from pydantic import Field, model_validator

from app.schemas.activity import ContactRef
from app.schemas.base import Schema
from app.services.dates import UpcomingDate

Recurrence = Literal["once", "weekly", "monthly", "quarterly", "six_months", "yearly", "rrule"]
RecurFrom = Literal["due_date", "completion"]
MAX_MESSAGE = 500
MAX_KEEP_IN_TOUCH_DAYS = 3650


class Reminder(Schema):
    reminder_id: str = Field(default_factory=lambda: str(uuid4()))
    contact_id: str | None = None  # none: a general reminder
    message: str
    due_at: datetime
    recurrence: Recurrence = "once"
    rrule: str | None = None  # when recurrence is "rrule", e.g. "FREQ=MONTHLY;BYDAY=1MO"
    # due_date: the next one keeps the schedule. completion: it comes one interval after you
    # complete it ("water the plants a week after I last did").
    recur_from: RecurFrom = "due_date"
    # Where the schedule counts from, so a monthly reminder on the 31st comes back on the 31st
    # (or the month's last day), not on the 28th forever after February.
    anchor_at: datetime
    completed_at: datetime | None = None  # set when a reminder is done for good
    last_completed_at: datetime | None = None
    snoozed_until: datetime | None = None
    last_notified_at: datetime | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    created_by: str


def next_at(reminder: Reminder) -> datetime:
    """When a reminder is due, counting a snooze."""
    return max(reminder.due_at, reminder.snoozed_until) if reminder.snoozed_until else reminder.due_at


class _Repeat(Schema):
    @model_validator(mode="after")
    def _rule(self):
        recurrence = getattr(self, "recurrence", None)
        rrule = getattr(self, "rrule", None)
        if recurrence == "rrule" and not rrule:
            raise ValueError("A custom repeat needs an rrule")
        if rrule and recurrence not in (None, "rrule"):
            raise ValueError("rrule is only for recurrence \"rrule\"")
        return self


class ReminderCreate(_Repeat):
    message: str = Field(min_length=1, max_length=MAX_MESSAGE)
    due_at: datetime
    contact_id: str | None = Field(default=None, description="The person it's about; none for a general reminder.")
    recurrence: Recurrence = "once"
    rrule: str | None = Field(default=None, max_length=300, description='An RFC 5545 RRULE, e.g. "FREQ=MONTHLY;BYDAY=1MO".')
    recur_from: RecurFrom = "due_date"


class ReminderUpdate(_Repeat):
    """Only the fields given change. A new `due_at` or repeat restarts the schedule from `due_at`."""

    message: str | None = Field(default=None, min_length=1, max_length=MAX_MESSAGE)
    due_at: datetime | None = None
    contact_id: str | None = None
    recurrence: Recurrence | None = None
    rrule: str | None = Field(default=None, max_length=300)
    recur_from: RecurFrom | None = None


class SnoozeRequest(Schema):
    until: datetime = Field(description="Hide it until then.")


class ReminderView(Reminder):
    contact: ContactRef | None = None
    next_at: datetime  # due_at, or snoozed_until when later
    overdue: bool = False


class KeepInTouchRequest(Schema):
    days: int | None = Field(default=None, ge=1, le=MAX_KEEP_IN_TOUCH_DAYS, description="Be in touch at least this often; null turns it off.")


class KeepInTouch(Schema):
    contact_id: str
    display_name: str | None = None
    keep_in_touch_days: int | None = None
    last_interaction_at: datetime | None = None
    due_at: datetime | None = None  # last_interaction_at + keep_in_touch_days; none if never in touch
    overdue: bool = False
    days_overdue: int | None = None


class DueList(Schema):
    reminders: list[ReminderView]
    overdue_contacts: list[KeepInTouch]
    dates: list[UpcomingDate]
