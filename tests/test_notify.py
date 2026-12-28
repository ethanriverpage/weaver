"""Reminder notifications over ntfy, SMTP and Matrix (all faked), sent once per occurrence."""

from __future__ import annotations

import dataclasses
import logging
import threading
import time
from datetime import UTC, datetime, timedelta

import httpx
import respx

from app.schemas.reminders import ReminderCreate
from app.services.notify import (
    MatrixChannel,
    Notification,
    Notifier,
    NotifyError,
    NtfyChannel,
    SmtpChannel,
    channels_from,
)
from tests.helpers import api_client

NOW = datetime(2026, 12, 21, 15, 0, tzinfo=UTC)
NOTE = Notification(title="Weaver reminder", message="Call about the trip", url="https://weaver.example/console/reminders", key="r1|2026-12-21T15:00:00+00:00")


class Recorder:
    def __init__(self, name: str = "fake", fail: bool = False, delay: float = 0) -> None:
        self.name, self.fail, self.delay = name, fail, delay
        self.sent: list[Notification] = []
        self.lock = threading.Lock()

    def send(self, note: Notification) -> None:
        time.sleep(self.delay)
        if self.fail:
            raise NotifyError(f"{self.name}: HTTP 500")
        with self.lock:
            self.sent.append(note)


def notifier(services, channels, *, clock=None, **settings_changes) -> Notifier:
    settings = dataclasses.replace(services.settings, weaver_base_url="https://weaver.example", **settings_changes)
    return Notifier(services.store, services.reminders, settings, channels=channels, clock=clock or (lambda: NOW))


def remind(services, message: str, due: datetime, **extra):
    return services.reminders.create(ReminderCreate(message=message, due_at=due, **extra), created_by="admin")


# ---------------------------------------------------------------------- sending once


def test_no_channel_configured_sends_nothing_and_marks_nothing(services):
    reminder = remind(services, "Call", NOW - timedelta(minutes=5))
    quiet = Notifier(services.store, services.reminders, services.settings, clock=lambda: NOW)
    assert quiet.channels == [] and quiet.run() == 0
    assert services.reminders.get(reminder.reminder_id).last_notified_at is None
    assert [c.configured for c in quiet.status().channels] == [False, False, False]


def test_each_occurrence_is_sent_once(services):
    fake = Recorder()
    weekly = remind(services, "Water the plants", NOW - timedelta(minutes=5), recurrence="weekly")
    remind(services, "Later", NOW + timedelta(days=7) - timedelta(hours=1))
    run = notifier(services, [fake])
    assert run.run() == 1 and run.run() == 0
    assert [n.message for n in fake.sent] == ["Water the plants"] and fake.sent[0].url == "https://weaver.example/console/reminders"

    # Completing moves it a week on; when that comes it's sent again.
    services.reminders.complete(weekly.reminder_id, now=NOW)
    week_later = notifier(services, [fake], clock=lambda: NOW + timedelta(days=7))
    assert week_later.run() == 2  # "Later" too, now due
    assert [n.message for n in fake.sent].count("Water the plants") == 2


def test_a_snooze_sends_again_when_it_ends_and_old_reminders_are_not_pushed(services):
    fake = Recorder()
    reminder = remind(services, "Book the table", NOW - timedelta(minutes=1), contact_id=None)
    remind(services, "From last week", NOW - timedelta(days=7))
    notifier(services, [fake]).run()
    assert [n.message for n in fake.sent] == ["Book the table"]  # the week-old one stays in the Due panel
    services.reminders.snooze(reminder.reminder_id, NOW + timedelta(hours=1))
    assert notifier(services, [fake], clock=lambda: NOW + timedelta(minutes=30)).run() == 0
    assert notifier(services, [fake], clock=lambda: NOW + timedelta(hours=1, minutes=1)).run() == 1
    assert len(fake.sent) == 2


def test_two_workers_send_each_reminder_once(services):
    fake = Recorder(delay=0.02)  # slow enough that the workers overlap
    for n in range(5):
        remind(services, f"Reminder {n}", NOW - timedelta(minutes=n + 1))
    workers = [notifier(services, [fake]) for _ in range(2)]
    start = threading.Barrier(2)

    def work(worker):
        start.wait()
        worker.run()

    threads = [threading.Thread(target=work, args=(w,)) for w in workers]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(n.message for n in fake.sent) == [f"Reminder {n}" for n in range(5)]


def test_a_failure_on_every_channel_is_retried_but_one_success_is_enough(services, caplog):
    broken, working = Recorder("broken", fail=True), Recorder("working")
    reminder = remind(services, "Call", NOW - timedelta(minutes=1))
    with caplog.at_level(logging.WARNING, logger="weaver.notify"):
        assert notifier(services, [broken]).run() == 0
    assert services.reminders.get(reminder.reminder_id).last_notified_at is None  # released for a retry
    assert "broken: HTTP 500" in caplog.text
    assert notifier(services, [broken, working]).run() == 1
    assert notifier(services, [broken, working]).run() == 0  # sent once is enough
    assert len(working.sent) == 1


def test_contact_reminders_link_to_the_contact_and_carry_only_the_message(services, app):
    contact = api_client(app).post("/contacts/new", json={"name": {"first": "Ada", "last": "Lovelace"}}).json()
    api_client(app).post("/journal", json={"body": "Private journal text.", "contact_ids": [contact["contact_id"]]})
    fake = Recorder()
    remind(services, "Ask about Turin", NOW - timedelta(minutes=1), contact_id=contact["contact_id"])
    notifier(services, [fake]).run()
    [note] = fake.sent
    assert note.url == f"https://weaver.example/console/contacts/{contact['contact_id']}"
    assert "Private journal text" not in f"{note.title}{note.message}{note.url}"


def test_the_daily_digest_is_sent_once_after_its_hour(services):
    fake = Recorder()
    remind(services, "Due today", NOW - timedelta(days=3))  # too old to push on its own
    early = notifier(services, [fake], clock=lambda: NOW.replace(hour=7), notify_digest_hour=8)
    assert early.run() == 0
    later = [notifier(services, [fake], notify_digest_hour=8) for _ in range(2)]
    assert sum(w.run() for w in later) == 1
    [digest] = fake.sent
    assert digest.title == "Weaver: today" and digest.message.startswith("1 reminder due") and "Due today" not in digest.message
    assert notifier(services, [fake], clock=lambda: NOW + timedelta(days=1), notify_digest_hour=8).run() == 1  # the next day


# ---------------------------------------------------------------------- channels


def test_channels_come_from_the_environment(settings):
    assert channels_from(settings) == ([], [])
    full = dataclasses.replace(settings, ntfy_url="https://ntfy.example/weaver", smtp_host="mail.example", smtp_from="weaver@example.com", smtp_to="me@example.com, you@example.com", matrix_homeserver="https://matrix.example", matrix_token="syt_secret", matrix_room="!room:example")
    channels, warnings = channels_from(full)
    assert [c.name for c in channels] == ["ntfy", "smtp", "matrix"] and warnings == []
    assert channels[1].recipients == ["me@example.com", "you@example.com"]
    half = dataclasses.replace(settings, ntfy_token="tk", smtp_host="mail.example", matrix_room="!room:example", smtp_tls="starttls")
    channels, warnings = channels_from(half)
    assert channels == [] and len(warnings) == 3 and all("tk" not in w and "mail.example" not in w for w in warnings)
    assert channels_from(dataclasses.replace(full, smtp_tls="tls1"))[1] == ["WEAVER_SMTP_TLS must be starttls, ssl or none; email is off"]


@respx.mock
def test_ntfy_posts_the_message_with_a_title_link_and_token():
    route = respx.post("https://ntfy.example/weaver-topic").mock(return_value=httpx.Response(200))
    NtfyChannel("https://ntfy.example/weaver-topic", "tk_secret").send(NOTE)
    request = route.calls.last.request
    assert request.headers["Title"] == "Weaver reminder" and request.headers["Click"] == NOTE.url and request.headers["Authorization"] == "Bearer tk_secret"
    assert request.content.decode().startswith("Call about the trip")
    respx.post("https://ntfy.example/weaver-topic").mock(return_value=httpx.Response(403))
    try:
        NtfyChannel("https://ntfy.example/weaver-topic", "tk_secret").send(NOTE)
        raise AssertionError("expected a failure")
    except NotifyError as exc:
        assert str(exc) == "ntfy: HTTP 403"  # no topic URL, no token


@respx.mock
def test_matrix_sends_a_message_with_a_stable_transaction_id():
    route = respx.put(url__regex=r"https://matrix\.example/_matrix/client/v3/rooms/%21room%3Aexample\.org/send/m\.room\.message/[0-9a-f]{32}").mock(return_value=httpx.Response(200, json={"event_id": "$e"}))
    channel = MatrixChannel("https://matrix.example/", "syt_secret", "!room:example.org")
    channel.send(NOTE)
    channel.send(NOTE)
    first, second = route.calls
    assert first.request.url == second.request.url  # a retry of the same occurrence is the same event
    assert first.request.headers["Authorization"] == "Bearer syt_secret"
    body = first.request.read().decode()
    assert "Call about the trip" in body and '"msgtype":"m.text"' in body.replace(" ", "")
    route.side_effect = httpx.ConnectError("boom syt_secret")
    try:
        channel.send(NOTE)
        raise AssertionError("expected a failure")
    except NotifyError as exc:
        assert str(exc) == "matrix: ConnectError"


class FakeSMTP:
    instances: list[FakeSMTP] = []

    def __init__(self, host, port, timeout=None, context=None, fail=False):
        self.host, self.port, self.calls, self.messages = host, port, [], []
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.calls.append("quit")

    def starttls(self, context=None):
        self.calls.append("starttls")

    def login(self, username, password):
        self.calls.append(("login", username))
        if password == "wrong":
            import smtplib

            raise smtplib.SMTPAuthenticationError(535, b"bad credentials for wrong")

    def send_message(self, message):
        self.messages.append(message)


def test_smtp_uses_starttls_or_ssl_and_logs_in():
    FakeSMTP.instances.clear()
    SmtpChannel("mail.example", 587, "starttls", "weaver@example.com", ["me@example.com"], "weaver", "pw", smtp_factory=FakeSMTP).send(NOTE)
    [server] = FakeSMTP.instances
    assert server.calls == ["starttls", ("login", "weaver"), "quit"] and (server.host, server.port) == ("mail.example", 587)
    [message] = server.messages
    assert message["Subject"] == "Weaver reminder" and message["To"] == "me@example.com" and NOTE.url in message.get_content()

    SmtpChannel("mail.example", 465, "ssl", "weaver@example.com", ["me@example.com"], smtp_ssl_factory=FakeSMTP).send(NOTE)
    assert FakeSMTP.instances[-1].calls == ["quit"]  # implicit TLS, no login without credentials
    try:
        SmtpChannel("mail.example", 587, "starttls", "weaver@example.com", ["me@example.com"], "weaver", "wrong", smtp_factory=FakeSMTP).send(NOTE)
        raise AssertionError("expected a failure")
    except NotifyError as exc:
        assert str(exc) == "smtp: SMTPAuthenticationError"


# ---------------------------------------------------------------------- admin


def test_admin_status_and_test_message(app, services):
    client = api_client(app)
    assert client.get("/admin/notifications").json() == {"channels": [{"name": "ntfy", "configured": False}, {"name": "smtp", "configured": False}, {"name": "matrix", "configured": False}], "digest_hour": None, "warnings": []}
    assert client.post("/admin/notifications/test").status_code == 409
    fake = Recorder("ntfy")
    services.notifier.channels = [fake]
    result = client.post("/admin/notifications/test").json()
    assert result == {"sent": ["ntfy"], "failed": []} and fake.sent[0].message.startswith("Test notification")


def test_the_scheduler_tick_sends_reminders(services):
    import asyncio

    from app.services.sync.scheduler import Scheduler

    fake = Recorder()
    remind(services, "From the scheduler", NOW - timedelta(minutes=1))
    asyncio.run(Scheduler(services.sync_jobs, notifier=notifier(services, [fake])).tick())
    assert [n.message for n in fake.sent] == ["From the scheduler"]
