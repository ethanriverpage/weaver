"""Reminders, recurrence, keep in touch, the due list, the ICS feed and the agent API."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from icalendar import Calendar

from app.services.recurrence import RecurrenceError, next_after, normalize_rrule, zone
from tests.helpers import api_client, bearer_headers, import_vcard

NY = zone("America/New_York")


def card(uid: str, fn: str, email: str, extra: str = "") -> str:
    first, last = fn.split()[0], fn.split()[-1]
    lines = ["BEGIN:VCARD", "VERSION:3.0", f"UID:{uid}", f"FN:{fn}", f"N:{last};{first};;;", f"EMAIL;type=INTERNET:{email}", *extra.strip().splitlines(), "END:VCARD"]
    return "\r\n".join(line for line in lines if line) + "\r\n"


def people(services):
    ada = import_vcard(services, card("ada", "Ada Lovelace", "ada@example.com", "CATEGORIES:family"))
    zoe = import_vcard(services, card("zoe", "Zoë Adams", "zoe@example.com"))
    return ada, zoe


def utc(*args) -> datetime:
    return datetime(*args, tzinfo=UTC)


# ---------------------------------------------------------------------- recurrence maths


def test_monthly_on_the_31st_falls_on_month_ends_and_comes_back():
    anchor = utc(2026, 1, 31, 14)  # 9:00 in New York
    feb = next_after("monthly", anchor, anchor, NY)
    mar = next_after("monthly", anchor, feb, NY)
    apr = next_after("monthly", anchor, mar, NY)
    assert [d.astimezone(NY).date().isoformat() for d in (feb, mar, apr)] == ["2026-02-28", "2026-03-31", "2026-04-30"]
    assert {d.astimezone(NY).hour for d in (feb, mar, apr)} == {9}  # the wall clock holds across DST


def test_weekly_keeps_the_wall_clock_across_dst():
    monday = utc(2026, 3, 2, 14)  # 9:00 EST
    after = next_after("weekly", monday, monday, NY)
    assert after == utc(2026, 3, 9, 13)  # 9:00 EDT
    fall = utc(2026, 10, 26, 13)  # 9:00 EDT
    assert next_after("weekly", fall, fall, NY) == utc(2026, 11, 2, 14)  # 9:00 EST


def test_other_intervals_leap_days_and_long_gaps():
    leap = utc(2024, 2, 29, 12)
    assert next_after("yearly", leap, leap, zone("UTC")) == utc(2025, 2, 28, 12)
    assert next_after("quarterly", utc(2026, 1, 15), utc(2026, 1, 15), zone("UTC")) == utc(2026, 4, 15)
    assert next_after("six_months", utc(2026, 1, 15), utc(2026, 1, 15), zone("UTC")) == utc(2026, 7, 15)
    assert next_after("weekly", utc(2020, 1, 6), utc(2026, 12, 21, 12), zone("UTC")) == utc(2026, 12, 28)  # jumps, doesn't crawl
    assert next_after("once", utc(2026, 1, 1), utc(2026, 1, 1), zone("UTC")) is None


def test_rrules_are_checked_and_followed():
    assert normalize_rrule("rrule:freq=monthly;byday=1mo") == "FREQ=MONTHLY;BYDAY=1MO"
    for bad in ("", "FREQ=SOMETIMES", "DTSTART:20260101T000000Z\nFREQ=DAILY"):
        with pytest.raises(RecurrenceError):
            normalize_rrule(bad)
    start = utc(2026, 1, 5, 14)
    assert next_after("rrule", start, start, NY, "FREQ=MONTHLY;BYDAY=1MO") == utc(2026, 2, 2, 14)
    assert next_after("rrule", start, utc(2026, 3, 1), NY, "FREQ=WEEKLY;COUNT=2") is None


# ---------------------------------------------------------------------- reminders


def test_create_list_edit_and_delete_reminders(app, services, store):
    ada, _ = people(services)
    client = api_client(app)
    seq = store.get(ada.contact_id).sync_seq
    call = client.post("/reminders", json={"message": "Call about the Engine", "due_at": "2026-12-01T15:00:00Z", "contact_id": ada.contact_id})
    assert call.status_code == 201, call.text
    call = call.json()
    assert call["contact"]["display_name"] == "Ada Lovelace" and call["overdue"] is True and call["next_at"] == call["due_at"]
    general = client.post("/reminders", json={"message": "Renew passport", "due_at": "2030-01-01T09:00:00Z"}).json()
    assert general["contact"] is None and general["overdue"] is False
    assert store.get(ada.contact_id).sync_seq == seq  # Weaver-only

    assert [r["reminder_id"] for r in client.get("/reminders").json()] == [call["reminder_id"], general["reminder_id"]]
    assert [r["reminder_id"] for r in client.get("/reminders", params={"contact_id": ada.contact_id}).json()] == [call["reminder_id"]]
    assert [r["reminder_id"] for r in client.get("/reminders", params={"due_before": "2027-01-01T00:00:00Z"}).json()] == [call["reminder_id"]]

    edited = client.patch(f"/reminders/{general['reminder_id']}", json={"message": "Renew both passports", "contact_id": ada.contact_id})
    assert edited.status_code == 200 and edited.json()["contact_id"] == ada.contact_id
    assert client.patch(f"/reminders/{general['reminder_id']}", json={"message": None}).status_code == 422
    assert client.patch(f"/reminders/{general['reminder_id']}", json={"recurrence": "rrule", "rrule": "FREQ=NEVER"}).status_code == 422
    assert client.post("/reminders", json={"message": "x", "due_at": "2026-12-01T00:00:00Z", "recurrence": "rrule"}).status_code == 422
    assert client.post("/reminders", json={"message": "x", "due_at": "2026-12-01T00:00:00Z", "contact_id": "missing"}).status_code == 422
    assert client.delete(f"/reminders/{general['reminder_id']}").status_code == 204
    assert client.get(f"/reminders/{general['reminder_id']}").status_code == 404


def test_complete_a_one_off_and_repeating_reminders(app, services):
    client = api_client(app)
    once = client.post("/reminders", json={"message": "Send the card", "due_at": "2026-12-01T09:00:00Z"}).json()
    done = client.post(f"/reminders/{once['reminder_id']}/complete").json()
    assert done["completed_at"] and client.get("/reminders").json() == []
    assert [r["reminder_id"] for r in client.get("/reminders", params={"state": "done"}).json()] == [once["reminder_id"]]
    assert client.post(f"/reminders/{once['reminder_id']}/complete").status_code == 422

    # From the due date: an overdue one skips ahead to the next date after now, on schedule.
    future = datetime.now(UTC) + timedelta(days=3)
    weekly = client.post("/reminders", json={"message": "Water the plants", "due_at": "2026-01-05T09:00:00Z", "recurrence": "weekly"}).json()
    moved = client.post(f"/reminders/{weekly['reminder_id']}/complete").json()
    due = datetime.fromisoformat(moved["due_at"])
    assert moved["completed_at"] is None and moved["last_completed_at"] and due > datetime.now(UTC) and due.weekday() == 0 and due.hour == 9
    # Completing early keeps the schedule too.
    early = client.post("/reminders", json={"message": "Pay rent", "due_at": future.isoformat(), "recurrence": "monthly"}).json()
    after = client.post(f"/reminders/{early['reminder_id']}/complete").json()
    assert datetime.fromisoformat(after["due_at"]).day == future.day or datetime.fromisoformat(after["due_at"]).day >= 28

    # From completion: the next one is an interval after you did it.
    loose = client.post("/reminders", json={"message": "Check in", "due_at": "2026-01-01T09:00:00Z", "recurrence": "weekly", "recur_from": "completion"}).json()
    before = datetime.now(UTC)
    nxt = datetime.fromisoformat(client.post(f"/reminders/{loose['reminder_id']}/complete").json()["due_at"])
    assert timedelta(days=7) - timedelta(seconds=5) < nxt - before < timedelta(days=7, seconds=5)

    limited = client.post("/reminders", json={"message": "Twice", "due_at": "2026-01-05T09:00:00Z", "recurrence": "rrule", "rrule": "FREQ=WEEKLY;COUNT=2"}).json()
    assert client.post(f"/reminders/{limited['reminder_id']}/complete").json()["completed_at"]  # the rule has run out


def test_snooze(app, services):
    client = api_client(app)
    reminder = client.post("/reminders", json={"message": "Book the table", "due_at": "2026-12-01T09:00:00Z"}).json()
    later = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    snoozed = client.post(f"/reminders/{reminder['reminder_id']}/snooze", json={"until": later}).json()
    assert snoozed["overdue"] is False and snoozed["next_at"] == snoozed["snoozed_until"]
    assert client.get("/reminders", params={"due_before": datetime.now(UTC).isoformat()}).json() == []
    # Completing clears the snooze; a past snooze doesn't hide it.
    client.post(f"/reminders/{reminder['reminder_id']}/snooze", json={"until": "2026-11-01T00:00:00Z"})
    assert client.get(f"/reminders/{reminder['reminder_id']}").json()["overdue"] is True


def test_reminders_of_a_deleted_contact_drop_out_and_merges_carry_them(app, services, store):
    ada, zoe = people(services)
    client = api_client(app)
    mine = client.post("/reminders", json={"message": "Ada's thing", "due_at": "2026-12-01T09:00:00Z", "contact_id": ada.contact_id}).json()
    theirs = client.post("/reminders", json={"message": "Zoë's thing", "due_at": "2026-12-02T09:00:00Z", "contact_id": zoe.contact_id}).json()
    client.put(f"/contacts/{zoe.contact_id}/keep-in-touch", json={"days": 30})

    winner = client.post("/contacts/merge", json={"contact_ids": [ada.contact_id, zoe.contact_id]}).json()["contact_id"]
    assert {r["reminder_id"] for r in client.get("/reminders", params={"contact_id": winner}).json()} == {mine["reminder_id"], theirs["reminder_id"]}
    assert store.get(winner).keep_in_touch_days == 30
    client.post(f"/contacts/{winner}/unmerge", params={"force": True})
    assert [r["reminder_id"] for r in client.get("/reminders", params={"contact_id": zoe.contact_id}).json()] == [theirs["reminder_id"]]
    assert store.get(ada.contact_id).keep_in_touch_days is None and store.get(zoe.contact_id).keep_in_touch_days == 30

    client.delete(f"/contacts/{zoe.contact_id}")
    assert [r["reminder_id"] for r in client.get("/reminders").json()] == [mine["reminder_id"]]


# ---------------------------------------------------------------------- keep in touch and due


def test_keep_in_touch_goes_overdue_and_an_interaction_resets_it(app, services, store):
    ada, zoe = people(services)
    client = api_client(app)
    seq = store.get(ada.contact_id).sync_seq
    never = client.put(f"/contacts/{ada.contact_id}/keep-in-touch", json={"days": 30}).json()
    assert never == {**never, "keep_in_touch_days": 30, "overdue": True, "last_interaction_at": None, "due_at": None}
    assert store.get(ada.contact_id).sync_seq == seq and store.get(ada.contact_id).keep_in_touch_days == 30

    old = (datetime.now(UTC) - timedelta(days=45)).isoformat()
    client.post(f"/contacts/{ada.contact_id}/interactions", json={"summary": "Old call.", "occurred_at": old})
    view = client.get(f"/contacts/{ada.contact_id}/keep-in-touch").json()
    assert view["overdue"] is True and view["days_overdue"] == 15
    assert [c["contact_id"] for c in client.get("/due").json()["overdue_contacts"]] == [ada.contact_id]

    client.post(f"/contacts/{ada.contact_id}/interactions", json={"summary": "Lunch."})
    assert client.get(f"/contacts/{ada.contact_id}/keep-in-touch").json()["overdue"] is False
    assert client.get("/due").json()["overdue_contacts"] == []

    assert client.put(f"/contacts/{ada.contact_id}/keep-in-touch", json={"days": 0}).status_code == 422
    assert client.put(f"/contacts/{ada.contact_id}/keep-in-touch", json={"days": None}).json()["keep_in_touch_days"] is None
    assert client.put("/contacts/missing/keep-in-touch", json={"days": 7}).status_code == 404
    client.delete(f"/contacts/{zoe.contact_id}")
    assert client.put(f"/contacts/{zoe.contact_id}/keep-in-touch", json={"days": 7}).status_code == 422


def test_the_due_list(app, services):
    import_vcard(services, card("bd", "Bea Day", "bea@example.com", f"BDAY:{datetime.now(UTC).date().replace(year=1990).isoformat()}"))
    client = api_client(app)
    client.post("/reminders", json={"message": "Due", "due_at": (datetime.now(UTC) - timedelta(hours=1)).isoformat()})
    client.post("/reminders", json={"message": "Later today", "due_at": (datetime.now(UTC) + timedelta(hours=2)).isoformat()})
    client.post("/reminders", json={"message": "Next week", "due_at": (datetime.now(UTC) + timedelta(days=7)).isoformat()})
    now = client.get("/due", params={"today": datetime.now(UTC).date().isoformat()}).json()
    assert [r["message"] for r in now["reminders"]] == ["Due"] and [d["display_name"] for d in now["dates"]] == ["Bea Day"]
    end_of_day = (datetime.now(UTC) + timedelta(hours=3)).isoformat()
    assert [r["message"] for r in client.get("/due", params={"until": end_of_day}).json()["reminders"]] == ["Due", "Later today"]


# ---------------------------------------------------------------------- the ICS feed


def test_the_calendar_feed_carries_open_reminders(app, services):
    ada, _ = people(services)
    client = api_client(app)
    client.post("/reminders", json={"message": "Ask about Turin", "due_at": "2027-01-10T15:00:00Z", "contact_id": ada.contact_id})
    client.post("/reminders", json={"message": "Renew passport", "due_at": "2027-02-01T09:00:00Z"})
    done = client.post("/reminders", json={"message": "Already done", "due_at": "2027-01-01T09:00:00Z"}).json()
    client.post(f"/reminders/{done['reminder_id']}/complete")

    url = client.post("/admin/ics-feeds", json={"label": "Phone"}).json()["url"]
    events = [e for e in Calendar.from_ical(TestClient(app).get("/" + url.split("/", 3)[3]).text).walk("VEVENT") if "REMINDER" in str(e.get("CATEGORIES").to_ical())]
    summaries = {str(e["SUMMARY"]): e for e in events}
    assert set(summaries) == {"Ask about Turin (Ada Lovelace)", "Renew passport"}
    turin = summaries["Ask about Turin (Ada Lovelace)"]
    assert turin.decoded("DTSTART") == utc(2027, 1, 10, 15) and str(turin["UID"]).startswith("reminder-") and f"/console/contacts/{ada.contact_id}" in str(turin["DESCRIPTION"])

    family = client.post("/admin/ics-feeds", json={"label": "Family", "tag": "family"}).json()["url"]
    tagged = Calendar.from_ical(TestClient(app).get("/" + family.split("/", 3)[3]).text).walk("VEVENT")
    assert {str(e["SUMMARY"]) for e in tagged if "REMINDER" in str(e.get("CATEGORIES").to_ical())} == {"Ask about Turin (Ada Lovelace)"}


# ---------------------------------------------------------------------- agent API


def test_agent_lists_due_creates_and_completes_reminders(app, services):
    ada, zoe = people(services)
    reader = TestClient(app, headers=bearer_headers(app, ["read"]))
    writer = TestClient(app, headers=bearer_headers(app, ["read", "write"], label="Annie"))
    api_client(app).put(f"/contacts/{zoe.contact_id}/keep-in-touch", json={"days": 14})

    assert reader.post("/api/v1/reminders", json={"message": "x", "due_at": "2026-12-01T00:00:00Z"}).status_code == 403
    soon = (datetime.now(UTC) + timedelta(days=2)).isoformat()
    made = writer.post("/api/v1/reminders", json={"message": "Ask how Turin went", "due_at": soon, "contact_id": ada.contact_id, "recurrence": "monthly"})
    assert made.status_code == 201, made.text
    assert made.json()["name"] == "Ada Lovelace" and made.json()["recurrence"] == "monthly"
    assert writer.post("/api/v1/reminders", json={"message": "x", "due_at": soon, "recurrence": "rrule"}).status_code == 422
    assert writer.post("/api/v1/reminders", json={"message": "x", "due_at": soon, "contact_id": "missing"}).status_code == 404

    due = reader.get("/api/v1/due").json()
    assert [r["message"] for r in due["reminders"]] == ["Ask how Turin went"] and "overdue" not in due["reminders"][0]
    assert due["overdue_contacts"] == [{"contact_id": zoe.contact_id, "name": "Zoë Adams", "keep_in_touch_days": 14, "never_in_touch": True}]
    assert reader.get("/api/v1/due", params={"days": 0}).json()["reminders"] == []

    completed = writer.post(f"/api/v1/reminders/{made.json()['reminder_id']}/complete").json()
    assert completed["due_at"] > soon and "done" not in completed
    assert writer.post("/api/v1/reminders/missing/complete").status_code == 404
