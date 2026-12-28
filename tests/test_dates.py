"""Upcoming dates, and the ICS feed of them."""

from __future__ import annotations

from datetime import UTC, date, datetime

import icalendar
import pytest
from fastapi.testclient import TestClient

from app.core.ratelimit import RateLimiter
from app.schemas.contact import Contact, Event, Provenance
from app.services.dates import event_uid, next_occurrence, parse_event, render_ics, upcoming
from tests.helpers import api_client, import_vcard

NOW = datetime(2026, 12, 21, tzinfo=UTC)


def person(name: str, *events: tuple[str, str], tags: list[str] | None = None, omit: bool = False, calendar: str | None = None) -> Contact:
    prov = Provenance(source="manual", source_record_id="x", source_field="events", imported_at=NOW)
    return Contact(display_name=name, created_at=NOW, updated_at=NOW, tags=tags or [], events=[Event(kind=k, value=v, omit_year=v.startswith("--") or omit, calendar=calendar, provenance=prov) for k, v in events])


# ---------------------------------------------------------------------- date maths


@pytest.mark.parametrize(("value", "today", "expected"), [
    ("1990-03-05", date(2026, 3, 5), date(2026, 3, 5)),  # today counts
    ("1990-03-05", date(2026, 3, 6), date(2027, 3, 5)),  # passed: next year
    ("2000-02-29", date(2026, 1, 1), date(2026, 2, 28)),  # leap day in a common year
    ("2000-02-29", date(2027, 3, 1), date(2028, 2, 29)),  # …and on the day in a leap year
    ("--01-02", date(2026, 12, 21), date(2027, 1, 2)),  # across the year boundary, no year
])
def test_next_occurrence(value, today, expected):
    [event] = person("A", ("birthday", value)).events
    assert next_occurrence(parse_event(event), today) == expected


def test_upcoming_window_order_ages_and_years():
    contacts = [
        person("Ada Lovelace", ("birthday", "1815-12-10"), ("anniversary", "1835-07-08")),
        person("Grace Hopper", ("birthday", "1906-12-09")),
        person("Juno Okafor", ("birthday", "--12-25")),
        person("Leap Person", ("birthday", "1996-02-29")),
    ]
    result = upcoming(contacts, date(2026, 12, 8), 30)
    assert [(d.display_name, d.date, d.days_until, d.years) for d in result.dates] == [
        ("Grace Hopper", date(2026, 12, 9), 1, 120),
        ("Ada Lovelace", date(2026, 12, 10), 2, 211),
        ("Juno Okafor", date(2026, 12, 25), 17, None),
    ]
    assert result.start == date(2026, 12, 8) and result.end == date(2027, 1, 7)
    year = upcoming(contacts, date(2026, 12, 8), 366)
    leap = next(d for d in year.dates if d.display_name == "Leap Person")
    assert (leap.date, leap.years) == (date(2027, 2, 28), 31)
    anniversary = next(d for d in year.dates if d.kind == "anniversary")
    assert (anniversary.date, anniversary.years) == (date(2027, 7, 8), 192)


def test_other_calendars_are_listed_not_converted_and_tags_filter():
    contacts = [
        person("Mei Chen", ("alternate_birthday", ";1990;10;12;;;"), calendar="chinese", tags=["Family"]),
        person("Broken Date", ("custom", "sometime in spring"), tags=["Family"]),
        person("Work Friend", ("birthday", "1990-12-22"), tags=["Work"]),
    ]
    result = upcoming(contacts, date(2026, 12, 21), 30, tag="family")
    assert result.dates == []
    assert [(d.display_name, d.reason, d.calendar) for d in result.not_converted] == [("Broken Date", "unreadable", None), ("Mei Chen", "other_calendar", "chinese")]
    assert [d.display_name for d in upcoming(contacts, date(2026, 12, 21), 30, tag="WORK").dates] == ["Work Friend"]


def test_the_endpoint_uses_active_contacts_only(app, services, store):
    ada = import_vcard(services, "BEGIN:VCARD\r\nVERSION:3.0\r\nUID:ada\r\nFN:Ada Lovelace\r\nN:Lovelace;Ada;;;\r\nBDAY:1815-12-10\r\nEND:VCARD\r\n")
    client = api_client(app, scopes=("read",))
    body = client.get("/dates/upcoming", params={"days": 30, "today": "2026-12-01"}).json()
    assert [(d["display_name"], d["date"], d["years"]) for d in body["dates"]] == [("Ada Lovelace", "2026-12-10", 211)]
    api_client(app).delete(f"/contacts/{ada.contact_id}")
    assert client.get("/dates/upcoming", params={"days": 30, "today": "2026-12-01"}).json()["dates"] == []
    assert client.get("/dates/upcoming", params={"days": 400}).status_code == 422


# ---------------------------------------------------------------------- ICS


def test_the_feed_is_valid_ics_with_yearly_all_day_events_and_stable_uids():
    contacts = [
        person("Ada, \"the Countess\"; Lovelace", ("birthday", "1815-12-10")),
        person("Juno Okafor", ("birthday", "--12-25"), ("custom", "2019-06-01")),
        person("Leap Person", ("birthday", "1996-02-29")),
        person("Mei Chen", ("alternate_birthday", ";1990;10;12;;;"), calendar="chinese"),
    ]
    contacts[1].events[1].label = "Met at the long, winding conference about mapping things across many places"
    text = render_ics(contacts, name="Weaver dates", base_url="https://weaver.example", now=NOW)
    assert all(len(line.encode()) <= 75 for line in text.split("\r\n"))
    calendar = icalendar.Calendar.from_ical(text)
    events = calendar.walk("VEVENT")
    assert len(events) == 4  # the Chinese-calendar date is left out
    by_summary = {str(e["SUMMARY"]): e for e in events}
    ada = by_summary["Ada, \"the Countess\"; Lovelace's birthday"]
    assert ada["DTSTART"].dt == date(1815, 12, 10) and ada["DTEND"].dt == date(1815, 12, 11)
    assert ada["RRULE"]["FREQ"] == ["YEARLY"]
    assert "Born 1815" in str(ada["DESCRIPTION"]) and "https://weaver.example/console/contacts/" in str(ada["DESCRIPTION"])
    assert by_summary["Juno Okafor's birthday"]["DTSTART"].dt == date(2000, 12, 25)
    assert str(by_summary["Juno Okafor: Met at the long, winding conference about mapping things across many places"]["SUMMARY"]).endswith("many places")
    leap = by_summary["Leap Person's birthday"]
    assert leap["RRULE"]["BYMONTH"] == [2] and leap["RRULE"]["BYMONTHDAY"] == [-1]
    assert str(ada["UID"]) == event_uid(contacts[0], contacts[0].events[0])
    again = icalendar.Calendar.from_ical(render_ics(contacts, name="Weaver dates", base_url="https://weaver.example", now=datetime(2027, 1, 1, tzinfo=UTC)))
    assert {str(e["UID"]) for e in again.walk("VEVENT")} == {str(e["UID"]) for e in events}


def _feed(app, **body) -> tuple[dict, str]:
    created = api_client(app).post("/admin/ics-feeds", json={"label": "Phone calendar", **body})
    assert created.status_code == 201, created.text
    data = created.json()
    return data, data["url"].split("://", 1)[1].split("/", 1)[1]


def test_feed_tokens_are_shown_once_filter_by_tag_and_revoke(app, services, store):
    import_vcard(services, "BEGIN:VCARD\r\nVERSION:3.0\r\nUID:ada\r\nFN:Ada Lovelace\r\nN:Lovelace;Ada;;;\r\nBDAY:1815-12-10\r\nCATEGORIES:Family\r\nEND:VCARD\r\n")
    import_vcard(services, "BEGIN:VCARD\r\nVERSION:3.0\r\nUID:grace\r\nFN:Grace Hopper\r\nN:Hopper;Grace;;;\r\nBDAY:1906-12-09\r\nEND:VCARD\r\n")
    everyone, path = _feed(app)
    assert path.startswith("feeds/wvr_ics_") and path.endswith(".ics")
    family, family_path = _feed(app, label="Family", tag="Family")
    anonymous = TestClient(app)
    response = anonymous.get(f"/{path}")
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/calendar")
    assert {str(e["SUMMARY"]) for e in icalendar.Calendar.from_ical(response.text).walk("VEVENT")} == {"Ada Lovelace's birthday", "Grace Hopper's birthday"}
    tagged = icalendar.Calendar.from_ical(anonymous.get(f"/{family_path}").text)
    assert [str(e["SUMMARY"]) for e in tagged.walk("VEVENT")] == ["Ada Lovelace's birthday"] and str(tagged["X-WR-CALNAME"]) == "Weaver: Family"

    listed = api_client(app).get("/admin/ics-feeds").json()
    assert {f["label"] for f in listed} == {"Phone calendar", "Family"} and all("url" not in f and "secret" not in f for f in listed)
    assert api_client(app).delete(f"/admin/ics-feeds/{everyone['credential_id']}").status_code == 200
    assert anonymous.get(f"/{path}").status_code == 404
    assert anonymous.get(f"/{family_path}").status_code == 200
    # A tampered or unknown token is a 404 too, and is logged without the token.
    assert anonymous.get(f"/{family_path.replace('.ics', 'x.ics')}").status_code == 404
    assert anonymous.get("/feeds/nonsense.ics").status_code == 404
    failures = store.list_auth_events(kind="feed_failure")
    assert len(failures) == 3 and not any("wvr_ics" in str(e.detail) for e in failures)


def test_feeds_need_admin_to_manage(app):
    reader = api_client(app, scopes=("read", "write"))
    assert reader.post("/admin/ics-feeds", json={"label": "x"}).status_code == 403
    assert reader.get("/admin/ics-feeds").status_code == 403


def test_the_feed_route_is_rate_limited(app, services):
    _, path = _feed(app)
    clock = [0.0]
    services.feed_limiter = RateLimiter(3, 60, clock=lambda: clock[0])
    anonymous = TestClient(app)
    assert [anonymous.get(f"/{path}").status_code for _ in range(4)] == [200, 200, 200, 429]
    limited = anonymous.get("/feeds/nonsense.ics")  # guessing tokens counts too
    assert limited.status_code == 429 and int(limited.headers["Retry-After"]) > 0
    clock[0] = 61
    assert anonymous.get(f"/{path}").status_code == 200
