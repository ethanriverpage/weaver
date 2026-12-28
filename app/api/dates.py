"""Upcoming dates and the ICS feed."""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from app.api.deps import ServicesDep, require_read
from app.services.auth import _client_ip
from app.services.dates import MAX_DAYS, UpcomingDates, render_ics, upcoming

logger = logging.getLogger("weaver.dates")
read_router = APIRouter(tags=["dates"], dependencies=[Depends(require_read)])
# Public: calendar apps can't send credentials, so the feed's secret is the token in its URL.
feed_router = APIRouter(tags=["dates"])


def today_in(timezone: str) -> date:
    try:
        return datetime.now(ZoneInfo(timezone)).date()
    except (ZoneInfoNotFoundError, ValueError):
        logger.warning("unknown_timezone timezone=%s; using UTC", timezone)
        return datetime.now(UTC).date()


@read_router.get("/dates/upcoming", response_model=UpcomingDates)
def upcoming_dates(
    svc: ServicesDep,
    days: int = Query(default=30, ge=1, le=MAX_DAYS, description="How far ahead to look"),
    today: date | None = Query(default=None, description="Count from this day (default: today in WEAVER_TIMEZONE); the console sends its own"),
    tag: str | None = Query(default=None, description="Only contacts with this tag"),
) -> UpcomingDates:
    """Birthdays, anniversaries and other dates of active contacts in the next `days` days, soonest
    first, with the age or number of years when the year is known. Dates in another calendar
    (Chinese, Hebrew) aren't converted: they're listed under `not_converted`."""
    return upcoming(svc.store.list_bare(), today or today_in(svc.settings.timezone), days, tag=tag)


@feed_router.get("/feeds/{token}.ics", response_class=Response, include_in_schema=False)
def ics_feed(token: str, request: Request, svc: ServicesDep) -> Response:
    """A calendar of every contact's dates (or one tag's), each a yearly all-day event, plus open
    reminders at their due time."""
    allowed, retry_after = svc.feed_limiter.allow(_client_ip(request) or "unknown")
    if not allowed:
        raise HTTPException(status_code=429, detail="Too many requests", headers={"Retry-After": str(retry_after)})
    credential = svc.auth.resolve_feed(token, ip=_client_ip(request))
    if credential is None:
        raise HTTPException(status_code=404, detail="No such feed")  # never says whether it existed
    name = f"Weaver: {credential.feed_tag}" if credential.feed_tag else "Weaver dates"
    contacts = svc.store.list_bare()
    by_id = {c.contact_id: c for c in contacts}
    reminders = [(r, by_id.get(r.contact_id) if r.contact_id else None) for r in svc.reminders.list(state="open")]
    body = render_ics(contacts, name=name, base_url=svc.settings.weaver_base_url, tag=credential.feed_tag, now=datetime.now(UTC), reminders=reminders)
    return Response(content=body, media_type="text/calendar; charset=utf-8", headers={"Cache-Control": "private, max-age=900", "Content-Disposition": 'inline; filename="weaver-dates.ics"'})
