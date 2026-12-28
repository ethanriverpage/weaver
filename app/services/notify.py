"""Reminder notifications: ntfy, SMTP email and Matrix.

Configured from the environment; every configured channel gets each notification, and with none
configured nothing is sent (Weaver runs as usual). A notification carries a reminder's message and
a link to the console, never notes or journal text. Errors are logged by channel and error type
only: a topic URL, token or password never reaches the logs.
"""

from __future__ import annotations

import hashlib
import logging
import smtplib
import ssl
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from email.message import EmailMessage
from typing import Protocol
from urllib.parse import quote

import httpx
from sqlalchemy import insert, select, update
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings
from app.core.storage import ContactStore
from app.db.tables import reminders_table, sync_state_table
from app.schemas.base import Schema
from app.services.reminders import ReminderService

logger = logging.getLogger("weaver.notify")

# Reminders that came due longer ago than this aren't pushed (the Due panel and the digest have
# them): turning a channel on later doesn't flood it with old reminders.
STALE_AFTER = timedelta(hours=24)
DIGEST_STATE = "notify_digest"


@dataclass(frozen=True, slots=True)
class Notification:
    title: str
    message: str
    url: str
    key: str  # stable per occurrence: Matrix uses it as the transaction id, so a retry isn't doubled


class Channel(Protocol):
    name: str

    def send(self, note: Notification) -> None: ...


class NotifyError(RuntimeError):
    """A channel failed. The text is safe to log (no URLs, tokens or addresses)."""


class NtfyChannel:
    name = "ntfy"

    def __init__(self, url: str, token: str | None = None, transport: httpx.BaseTransport | None = None) -> None:
        self.url, self.token, self.transport = url, token, transport

    def send(self, note: Notification) -> None:
        headers = {"Title": note.title.encode("utf-8").decode("latin-1", "replace"), "Click": note.url, "Tags": "bell"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        try:
            with httpx.Client(transport=self.transport, timeout=15) as client:
                response = client.post(self.url, content=f"{note.message}\n{note.url}".encode(), headers=headers)
        except httpx.HTTPError as exc:
            raise NotifyError(f"ntfy: {type(exc).__name__}") from None
        if response.status_code >= 300:
            raise NotifyError(f"ntfy: HTTP {response.status_code}")


class SmtpChannel:
    name = "smtp"

    def __init__(self, host: str, port: int, tls: str, sender: str, recipients: Sequence[str], username: str | None = None, password: str | None = None, smtp_factory: Callable[..., smtplib.SMTP] | None = None, smtp_ssl_factory: Callable[..., smtplib.SMTP] | None = None) -> None:
        self.host, self.port, self.tls, self.sender, self.recipients = host, port, tls, sender, list(recipients)
        self.username, self.password = username, password
        self.smtp_factory = smtp_factory or smtplib.SMTP
        self.smtp_ssl_factory = smtp_ssl_factory or smtplib.SMTP_SSL

    def send(self, note: Notification) -> None:
        email = EmailMessage()
        email["Subject"] = note.title
        email["From"] = self.sender
        email["To"] = ", ".join(self.recipients)
        email.set_content(f"{note.message}\n\n{note.url}\n")
        try:
            context = ssl.create_default_context()
            if self.tls == "ssl":
                server = self.smtp_ssl_factory(self.host, self.port, timeout=30, context=context)
            else:
                server = self.smtp_factory(self.host, self.port, timeout=30)
            with server:
                if self.tls == "starttls":
                    server.starttls(context=context)
                if self.username and self.password:
                    server.login(self.username, self.password)
                server.send_message(email)
        except (OSError, smtplib.SMTPException) as exc:
            raise NotifyError(f"smtp: {type(exc).__name__}") from None


class MatrixChannel:
    name = "matrix"

    def __init__(self, homeserver: str, token: str, room: str, transport: httpx.BaseTransport | None = None) -> None:
        self.homeserver, self.token, self.room, self.transport = homeserver.rstrip("/"), token, room, transport

    def send(self, note: Notification) -> None:
        txn = hashlib.sha256(note.key.encode()).hexdigest()[:32]
        url = f"{self.homeserver}/_matrix/client/v3/rooms/{quote(self.room, safe='')}/send/m.room.message/{txn}"
        body = {"msgtype": "m.text", "body": f"{note.title}: {note.message}\n{note.url}"}
        try:
            with httpx.Client(transport=self.transport, timeout=15) as client:
                response = client.put(url, json=body, headers={"Authorization": f"Bearer {self.token}"})
        except httpx.HTTPError as exc:
            raise NotifyError(f"matrix: {type(exc).__name__}") from None
        if response.status_code >= 300:
            raise NotifyError(f"matrix: HTTP {response.status_code}")


def channels_from(settings: Settings, transport: httpx.BaseTransport | None = None) -> tuple[list[Channel], list[str]]:
    """The fully configured channels, and a warning for each half-configured one (which is skipped)."""
    channels: list[Channel] = []
    warnings: list[str] = []
    if settings.ntfy_url:
        channels.append(NtfyChannel(settings.ntfy_url, settings.ntfy_token, transport))
    elif settings.ntfy_token:
        warnings.append("WEAVER_NTFY_TOKEN is set without WEAVER_NTFY_URL; ntfy is off")
    smtp = [settings.smtp_host, settings.smtp_from, settings.smtp_to]
    if all(smtp):
        if settings.smtp_tls not in ("starttls", "ssl", "none"):
            warnings.append("WEAVER_SMTP_TLS must be starttls, ssl or none; email is off")
        else:
            recipients = [r.strip() for r in (settings.smtp_to or "").split(",") if r.strip()]
            channels.append(SmtpChannel(settings.smtp_host, settings.smtp_port, settings.smtp_tls, settings.smtp_from, recipients, settings.smtp_username, settings.smtp_password))
    elif any(smtp) or settings.smtp_username or settings.smtp_password:
        warnings.append("Email needs WEAVER_SMTP_HOST, WEAVER_SMTP_FROM and WEAVER_SMTP_TO; email is off")
    matrix = [settings.matrix_homeserver, settings.matrix_token, settings.matrix_room]
    if all(matrix):
        channels.append(MatrixChannel(settings.matrix_homeserver, settings.matrix_token, settings.matrix_room, transport))
    elif any(matrix):
        warnings.append("Matrix needs WEAVER_MATRIX_HOMESERVER, WEAVER_MATRIX_TOKEN and WEAVER_MATRIX_ROOM; Matrix is off")
    return channels, warnings


class ChannelStatus(Schema):
    name: str
    configured: bool


class NotifyStatus(Schema):
    channels: list[ChannelStatus]
    digest_hour: int | None = None
    warnings: list[str]


class NotifyTestResult(Schema):
    sent: list[str]
    failed: list[str]


class Notifier:
    def __init__(self, store: ContactStore, reminders: ReminderService, settings: Settings, channels: list[Channel] | None = None, clock: Callable[[], datetime] | None = None) -> None:
        self.store = store
        self.reminders = reminders
        self.settings = settings
        found, self.warnings = channels_from(settings)
        self.channels = found if channels is None else channels
        self.clock = clock or (lambda: datetime.now(UTC))
        self.base_url = settings.weaver_base_url.rstrip("/")

    def status(self) -> NotifyStatus:
        names = {c.name for c in self.channels}
        return NotifyStatus(channels=[ChannelStatus(name=n, configured=n in names) for n in ("ntfy", "smtp", "matrix")], digest_hour=self.settings.notify_digest_hour, warnings=self.warnings)

    def _send(self, note: Notification) -> tuple[list[str], list[str]]:
        sent, failed = [], []
        for channel in self.channels:
            try:
                channel.send(note)
                sent.append(channel.name)
            except NotifyError as exc:
                failed.append(channel.name)
                logger.warning("notify_failed %s", exc)
            except Exception as exc:  # a broken channel must not stop the others
                failed.append(channel.name)
                logger.warning("notify_failed %s: %s", channel.name, type(exc).__name__)
        return sent, failed

    def test(self) -> NotifyTestResult:
        sent, failed = self._send(Notification(title="Weaver", message="Test notification: reminders will arrive here.", url=f"{self.base_url}/console/reminders", key=f"test-{self.clock().isoformat()}"))
        return NotifyTestResult(sent=sent, failed=failed)

    # ------------------------------------------------------------------ reminders

    def _claim(self, reminder_id: str, previous: datetime | None, now: datetime) -> bool:
        """Mark a reminder notified, only if nobody else did since we read it. The conditional
        UPDATE is what makes two workers (or two replicas) send each occurrence once."""
        r = reminders_table
        condition = r.c.last_notified_at.is_(None) if previous is None else r.c.last_notified_at == previous
        with self.store._connect() as connection:
            return connection.execute(update(r).where(r.c.reminder_id == reminder_id, condition).values(last_notified_at=now)).rowcount == 1

    def _release(self, reminder_id: str, previous: datetime | None, now: datetime) -> None:
        """Every channel failed: undo our claim so a later tick tries again."""
        r = reminders_table
        with self.store._connect() as connection:
            connection.execute(update(r).where(r.c.reminder_id == reminder_id, r.c.last_notified_at == now).values(last_notified_at=previous))

    def run(self) -> int:
        """Send what's newly due. Returns how many reminders were sent."""
        if not self.channels:
            return 0
        now = self.clock()
        count = 0
        for reminder in self.reminders.list(state="open", due_before=now):
            due = max(reminder.due_at, reminder.snoozed_until) if reminder.snoozed_until else reminder.due_at
            if reminder.last_notified_at is not None and reminder.last_notified_at >= due:
                continue  # this occurrence was sent
            if due < now - STALE_AFTER:
                continue
            if not self._claim(reminder.reminder_id, reminder.last_notified_at, now):
                continue  # another worker has it
            link = f"{self.base_url}/console/contacts/{reminder.contact_id}" if reminder.contact_id else f"{self.base_url}/console/reminders"
            sent, _ = self._send(Notification(title="Weaver reminder", message=reminder.message, url=link, key=f"{reminder.reminder_id}|{due.isoformat()}"))
            if sent:
                count += 1
                logger.info("reminder_notified reminder_id=%s channels=%s", reminder.reminder_id, ",".join(sent))
            else:
                self._release(reminder.reminder_id, reminder.last_notified_at, now)
        return count + self._digest(now)

    # ------------------------------------------------------------------ digest

    def _claim_day(self, day: date) -> bool:
        t = sync_state_table
        with self.store._connect() as connection:
            if connection.execute(update(t).where(t.c.name == DIGEST_STATE, t.c.value < day.toordinal()).values(value=day.toordinal())).rowcount == 1:
                return True
            if connection.execute(select(t.c.value).where(t.c.name == DIGEST_STATE)).scalar_one_or_none() is not None:
                return False
        try:
            with self.store._connect() as connection:
                connection.execute(insert(t).values(name=DIGEST_STATE, value=day.toordinal()))
            return True
        except IntegrityError:  # another worker created it first
            return False

    def _digest(self, now: datetime) -> int:
        hour = self.settings.notify_digest_hour
        if hour is None:
            return 0
        local = now.astimezone(self.reminders.tz)
        if local.hour < hour or not self._claim_day(local.date()):
            return 0
        end_of_day = datetime.combine(local.date() + timedelta(days=1), datetime.min.time(), self.reminders.tz)
        due = self.reminders.due(until=end_of_day, today=local.date(), days=1, now=now)
        parts = [f"{len(due.reminders)} reminder{'s' if len(due.reminders) != 1 else ''} due", f"{len(due.overdue_contacts)} {'person' if len(due.overdue_contacts) == 1 else 'people'} to get in touch with", f"{len(due.dates)} date{'s' if len(due.dates) != 1 else ''} today"]
        if not (due.reminders or due.overdue_contacts or due.dates):
            return 0
        sent, _ = self._send(Notification(title="Weaver: today", message=", ".join(parts) + ".", url=f"{self.base_url}/console", key=f"digest|{local.date().isoformat()}"))
        return 1 if sent else 0
