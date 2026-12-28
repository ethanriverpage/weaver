"""Calendars → interactions (Outlook calendarView and ICS subscriptions)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.schemas.contact import AccountConfig, SyncJob
from app.services.microsoft_auth import CALENDAR_SCOPE, SCOPES
from app.services.sync.job_types import JobConfigError, validate_job_config
from tests.helpers import api_client, import_vcard, microsoft_account

NOW = datetime(2026, 12, 21, 18, 0, tzinfo=UTC)


def vcard(uid: str, fn: str, email: str) -> str:
    first, last = fn.split()[0], fn.split()[-1]
    return f"BEGIN:VCARD\r\nVERSION:3.0\r\nUID:{uid}\r\nFN:{fn}\r\nN:{last};{first};;;\r\nEMAIL:{email}\r\nEND:VCARD\r\n"


def graph_event(uid: str, start: str, *, subject="Project sync", attendees=(), organizer="ethan@pagetek.example", **extra) -> dict:
    begins = datetime.fromisoformat(start)
    return {
        "iCalUId": uid,
        "subject": subject,
        "start": {"dateTime": begins.strftime("%Y-%m-%dT%H:%M:%S.0000000"), "timeZone": "UTC"},
        "end": {"dateTime": (begins + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S.0000000"), "timeZone": "UTC"},
        "location": {"displayName": "Room 4"},
        "attendees": [{"emailAddress": {"address": a}, "type": "required"} for a in attendees],
        "organizer": {"emailAddress": {"address": organizer}},
        "isAllDay": False,
        "sensitivity": "normal",
        "isCancelled": False,
        "bodyPreview": "Agenda: the confidential numbers",
        **extra,
    }


@pytest.fixture
def people(services):
    ada = import_vcard(services, vcard("ada", "Ada Lovelace", "ada@engine.example"))
    zoe = import_vcard(services, vcard("zoe", "Zoe Ng", "zoe@example.org"))
    me = import_vcard(services, vcard("me", "Ethan Page", "ethan@pagetek.example"))
    services.calendars.clock = lambda: NOW
    return ada, zoe, me


def outlook_job(services, *, scopes=(*SCOPES, CALENDAR_SCOPE), **config) -> tuple[SyncJob, object]:
    account, fake = microsoft_account(services)
    account.scopes = list(scopes)
    services.store.upsert_account(account)
    job = services.sync_jobs.create_job(SyncJob(name="Work calendar", source_system="microsoft_calendar", schedule_minutes=60, config={"account_id": account.account_id, **config}))
    return job, fake


def run(services, job):
    job, run = services.sync_jobs.run_job(job.job_id)
    assert run.status == "completed", run.error_summary
    return run.metadata["calendar"]


def meetings(services, job):
    return {i.external_id: i for i in services.activity.activity.list_interactions(source=f"calendar:{job.job_id}")}


def test_outlook_meetings_with_known_people_become_interactions(services, people):
    ada, zoe, me = people
    job, fake = outlook_job(services)
    fake.events = [
        graph_event("m1", "2026-12-10T15:00:00", attendees=["Ada@Engine.example", "stranger@else.example"]),
        graph_event("m2", "2026-12-11T15:00:00", subject="Strangers only", attendees=["stranger@else.example"]),
        graph_event("m3", "2026-12-12T15:00:00", subject="Doctor", attendees=["zoe@example.org"], sensitivity="private"),
        graph_event("m4", "2026-12-13T00:00:00", subject="Holiday", attendees=["zoe@example.org"], isAllDay=True),
        graph_event("m5", "2026-12-14T15:00:00", subject="All hands", attendees=["zoe@example.org", *(f"p{i}@pagetek.example" for i in range(30))]),
        graph_event("m6", "2026-12-15T15:00:00", subject="Called off", attendees=["zoe@example.org"], isCancelled=True),
        graph_event("m7", "2026-12-16T15:00:00", subject="Coffee", attendees=["zoe@example.org", "ada@engine.example"]),
        graph_event("old", "2026-08-01T15:00:00", attendees=["zoe@example.org"]),  # before the first run's 90 days
        graph_event("future", "2026-12-28T15:00:00", attendees=["zoe@example.org"]),  # hasn't happened
    ]
    result = run(services, job)
    assert result["created"] == 2 and result["skipped"] == {"no_known_contact": 1, "private": 1, "all_day": 1, "too_many_attendees": 1, "cancelled": 1}
    found = meetings(services, job)
    assert set(found) == {"m1", "m7"}
    first = found["m1"]
    # The organizer is the mailbox itself: matched to nobody, even though a contact has that address.
    assert (first.kind, first.title, first.location, first.contact_ids, first.summary) == ("meeting", "Project sync", "Room 4", [ada.contact_id], "")
    assert first.occurred_at == datetime(2026, 12, 10, 15, tzinfo=UTC) and first.ends_at == datetime(2026, 12, 10, 16, tzinfo=UTC)
    assert sorted(found["m7"].contact_ids) == sorted([ada.contact_id, zoe.contact_id])
    assert me.contact_id not in found["m7"].contact_ids
    assert services.store.get(zoe.contact_id).last_interaction_at == datetime(2026, 12, 16, 15, tzinfo=UTC)


def test_reruns_update_and_remove_instead_of_duplicating(services, people):
    ada, zoe, _ = people
    job, fake = outlook_job(services)
    fake.events = [graph_event("m1", "2026-12-10T15:00:00", attendees=["ada@engine.example"]), graph_event("m2", "2026-12-18T15:00:00", attendees=["zoe@example.org"])]
    run(services, job)
    found = meetings(services, job)
    # A note written on the synced interaction survives the next sync.
    services.activity.activity.save_interaction(found["m1"].model_copy(update={"summary": "My notes"}))
    assert run(services, job) == {"seen": 2, "created": 0, "updated": 0, "unchanged": 2, "removed": 0, "skipped": {}}
    fake.events = [graph_event("m1", "2026-12-10T16:00:00", subject="Project sync (moved)", attendees=["ada@engine.example", "zoe@example.org"]), graph_event("m2", "2026-12-18T15:00:00", attendees=["zoe@example.org"], isCancelled=True)]
    result = run(services, job)
    assert (result["updated"], result["removed"]) == (1, 1)
    found = meetings(services, job)
    assert set(found) == {"m1"} and found["m1"].title == "Project sync (moved)" and found["m1"].summary == "My notes"
    assert sorted(found["m1"].contact_ids) == sorted([ada.contact_id, zoe.contact_id])
    assert services.store.get(zoe.contact_id).last_interaction_at == datetime(2026, 12, 10, 16, tzinfo=UTC)


def test_filters_are_per_job_and_the_body_is_opt_in(services, people):
    job, fake = outlook_job(services, skip_private=False, skip_all_day=False, max_attendees=None, keep_body=True)
    fake.events = [graph_event("p", "2026-12-12T15:00:00", attendees=["zoe@example.org"], sensitivity="private")]
    run(services, job)
    assert meetings(services, job)["p"].summary == "Agenda: the confidential numbers"


def test_an_account_without_calendar_consent_fails_clearly(services, people):
    job, _ = outlook_job(services, scopes=SCOPES)
    _, failed = services.sync_jobs.run_job(job.job_id)
    assert failed.status == "failed" and "calendar=true" in failed.error_summary


def test_calendar_jobs_only_import():
    with pytest.raises(JobConfigError):
        validate_job_config("ics_calendar", {"account_id": "a"}, direction="two_way")
    with pytest.raises(JobConfigError):
        validate_job_config("ics_calendar", {"account_id": "a", "url": "https://secret.example/cal.ics"})  # the address belongs on the account


ICS = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Test//EN
BEGIN:VEVENT
UID:one-off@test
DTSTART:20261205T170000Z
DTEND:20261205T180000Z
SUMMARY:Dinner
LOCATION:The Bistro
ORGANIZER:mailto:me@home.example
ATTENDEE;CN=Ada:mailto:ada@engine.example
END:VEVENT
BEGIN:VEVENT
UID:weekly@test
DTSTART;TZID=America/New_York:20261201T090000
DTEND;TZID=America/New_York:20261201T093000
RRULE:FREQ=WEEKLY;COUNT=4
SUMMARY:Weekly with Zoe
ATTENDEE:mailto:zoe@example.org
END:VEVENT
BEGIN:VEVENT
UID:secret@test
DTSTART:20261206T170000Z
SUMMARY:Private
CLASS:PRIVATE
ATTENDEE:mailto:zoe@example.org
END:VEVENT
END:VCALENDAR
""".replace("\n", "\r\n")


def test_an_ics_subscription_expands_repeats(app, services, people):
    ada, zoe, _ = people
    client = api_client(app)
    created = client.post("/admin/accounts", json={"tenant_id": "default", "provider": "ics", "username": "Family calendar", "auth_mode": "basic", "secret_value": "https://calendar.example/private-abc123/basic.ics"})
    assert created.status_code in (200, 201), created.text
    account = created.json()
    assert account["has_secret"] and "private-abc123" not in created.text  # the address is a secret
    requests: list[httpx.Request] = []

    def serve(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, content=ICS.encode(), headers={"Content-Type": "text/calendar"})

    services.calendars.transport = httpx.MockTransport(serve)
    job = services.sync_jobs.create_job(SyncJob(name="Family", source_system="ics_calendar", schedule_minutes=60, config={"account_id": account["account_id"], "self_emails": ["me@home.example"]}))
    result = run(services, job)
    assert str(requests[0].url) == "https://calendar.example/private-abc123/basic.ics"
    found = meetings(services, job)
    weekly = sorted(k for k in found if k.startswith("weekly@test|"))
    assert len(weekly) == 3  # the 4th (Dec 22) hasn't happened yet
    assert found[weekly[0]].occurred_at == datetime(2026, 12, 1, 14, tzinfo=UTC)  # 9:00 New York
    assert found["one-off@test"].location == "The Bistro" and found["one-off@test"].contact_ids == [ada.contact_id]
    assert result["skipped"] == {"private": 1}
    assert run(services, job)["created"] == 0  # a re-run logs nothing twice


def test_connect_with_calendar_asks_for_calendars_read(services, monkeypatch):
    from dataclasses import replace

    monkeypatch.setattr(services.microsoft_auth, "settings", replace(services.microsoft_auth.settings, microsoft_client_id="test-client"))
    assert "Calendars.Read" in services.microsoft_auth.start(calendar=True)
    assert "Calendars.Read" not in services.microsoft_auth.start()


def test_refresh_uses_the_consented_scopes(services):
    from app.services.microsoft_auth import account_scopes, has_calendar

    old = AccountConfig(tenant_id="default", provider="microsoft", username="a@b.example", auth_mode="token", scopes=list(SCOPES))
    assert account_scopes(old) == SCOPES and not has_calendar(old)
    assert not has_calendar(AccountConfig(tenant_id="default", provider="microsoft", username="a@b.example", auth_mode="token"))
    assert has_calendar(AccountConfig(tenant_id="default", provider="microsoft", username="a@b.example", auth_mode="token", scopes=[*SCOPES, CALENDAR_SCOPE]))
