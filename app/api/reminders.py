"""Reminders, keep in touch and the due list. Weaver-only: none of it syncs to devices."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.dates import today_in
from app.api.deps import ServicesDep, WritePrincipal, require_read, require_write
from app.schemas.reminders import (
    DueList,
    KeepInTouch,
    KeepInTouchRequest,
    ReminderCreate,
    ReminderUpdate,
    ReminderView,
    SnoozeRequest,
)
from app.services.activity import ActivityError, ActivityNotFound
from app.services.dates import MAX_DAYS

read_router = APIRouter(tags=["reminders"], dependencies=[Depends(require_read)])
write_router = APIRouter(tags=["reminders"], dependencies=[Depends(require_write)])


def _errors(fn):
    try:
        return fn()
    except ActivityNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ActivityError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _view(svc: ServicesDep, reminder) -> ReminderView:
    return svc.reminders.views([reminder])[0]


@read_router.get("/reminders", response_model=list[ReminderView])
def list_reminders(
    svc: ServicesDep,
    state: Literal["open", "done", "all"] = Query(default="open", description="`open`: still to do (soonest first, counting snoozes); `done`: completed one-offs, most recent first"),
    contact_id: str | None = Query(default=None),
    due_before: datetime | None = Query(default=None, description="Only open ones due (or back from a snooze) by then"),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[ReminderView]:
    return svc.reminders.views(svc.reminders.list(state=state, contact_id=contact_id, due_before=due_before, limit=limit, offset=offset))


@read_router.get("/reminders/{reminder_id}", response_model=ReminderView)
def get_reminder(reminder_id: str, svc: ServicesDep) -> ReminderView:
    return _view(svc, _errors(lambda: svc.reminders.get(reminder_id)))


@write_router.post("/reminders", response_model=ReminderView, status_code=201)
def create_reminder(body: ReminderCreate, svc: ServicesDep, principal: WritePrincipal) -> ReminderView:
    """A reminder about someone (`contact_id`) or a general one. `recurrence` repeats it, counted
    from the due date or from when you complete it (`recur_from`)."""
    return _view(svc, _errors(lambda: svc.reminders.create(body, created_by=principal.username)))


@write_router.patch("/reminders/{reminder_id}", response_model=ReminderView)
def update_reminder(reminder_id: str, body: ReminderUpdate, svc: ServicesDep) -> ReminderView:
    return _view(svc, _errors(lambda: svc.reminders.update(reminder_id, body)))


@write_router.delete("/reminders/{reminder_id}", status_code=204)
def delete_reminder(reminder_id: str, svc: ServicesDep) -> None:
    _errors(lambda: svc.reminders.delete(reminder_id))


@write_router.post("/reminders/{reminder_id}/complete", response_model=ReminderView)
def complete_reminder(reminder_id: str, svc: ServicesDep) -> ReminderView:
    """Done: a one-off closes; a repeating one moves to its next occurrence."""
    return _view(svc, _errors(lambda: svc.reminders.complete(reminder_id)))


@write_router.post("/reminders/{reminder_id}/snooze", response_model=ReminderView)
def snooze_reminder(reminder_id: str, body: SnoozeRequest, svc: ServicesDep) -> ReminderView:
    return _view(svc, _errors(lambda: svc.reminders.snooze(reminder_id, body.until)))


@read_router.get("/contacts/{contact_id}/keep-in-touch", response_model=KeepInTouch)
def get_keep_in_touch(contact_id: str, svc: ServicesDep) -> KeepInTouch:
    contact = svc.store.get(contact_id)
    if contact is None:
        raise HTTPException(status_code=404, detail="Contact not found")
    return svc.reminders.keep_in_touch_of(contact)


@write_router.put("/contacts/{contact_id}/keep-in-touch", response_model=KeepInTouch)
def set_keep_in_touch(contact_id: str, body: KeepInTouchRequest, svc: ServicesDep) -> KeepInTouch:
    """Be in touch with this person at least every `days` days (null turns it off). They're
    overdue once the last interaction is older than that, or if there has never been one. Logging
    an interaction resets it. Weaver-only: the contact's ETag doesn't change."""
    return _errors(lambda: svc.reminders.set_keep_in_touch(contact_id, body.days))


@read_router.get("/due", response_model=DueList)
def due(
    svc: ServicesDep,
    until: datetime | None = Query(default=None, description="Reminders due by then (default: now). The console sends the end of its own day."),
    today: date | None = Query(default=None, description="Dates from this day (default: today in WEAVER_TIMEZONE)"),
    days: int = Query(default=1, ge=1, le=MAX_DAYS, description="Dates in [today, today + days)"),
) -> DueList:
    """Everything that needs you: reminders due, contacts you're overdue to be in touch with,
    and birthdays and other dates."""
    return svc.reminders.due(until=until or datetime.now(UTC), today=today or today_in(svc.settings.timezone), days=days)
