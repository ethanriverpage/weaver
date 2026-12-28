"""Webhooks: configuration, the delivery worker and its safety checks.

Each request is a JSON POST of the event envelope (`id`, `event`, `created_at`, `data`) with:

- `X-Weaver-Event`, `X-Weaver-Delivery` (one per attempt chain; a redelivery gets a new one) and
  `X-Weaver-Timestamp` (Unix seconds);
- `X-Weaver-Signature: sha256=<hex>`, an HMAC-SHA256 under the webhook's secret of
  `"<timestamp>.<body>"`. Receivers should check it and reject old timestamps.

Any 2xx is success. Anything else (or a timeout, or a redirect, which is never followed) is retried
with exponential backoff, up to `MAX_ATTEMPTS`. After `webhook_disable_after` failed attempts in a
row the webhook is turned off and a `sync_failure` review says so; turning it back on resets the
count. **SSRF:** the URL's host must resolve only to public addresses, unless the host or the
address is in `WEAVER_WEBHOOK_ALLOWLIST`. It is checked when saved and again before each send.
Secrets are encrypted at rest and shown once, when created or rotated; logs carry IDs and status
codes, never URLs or secrets.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import secrets
import socket
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from pydantic import Field
from sqlalchemy import delete, func, select, update

from app.core import webhook_outbox as outbox
from app.core.config import Settings
from app.core.security import SecretBox
from app.core.storage import ContactStore
from app.db.tables import webhook_deliveries_table, webhooks_table
from app.schemas.base import Schema
from app.services.reminders import ReminderService
from app.services.reviews import ReviewQueueService

logger = logging.getLogger("weaver.webhooks")

MAX_ATTEMPTS = 8
BACKOFF_BASE = timedelta(seconds=30)
BACKOFF_CAP = timedelta(hours=6)
LEASE = timedelta(minutes=2)
KEEP_FOR = timedelta(days=30)
REMINDER_STALE_AFTER = timedelta(hours=24)
BATCH = 50
TIMEOUT = 10.0
SECRET_PREFIX = "whsec_"

Resolver = Callable[[str, int], list[str]]


class WebhookError(ValueError):
    """422: the webhook can't be saved as given (bad URL, unknown event, refused address)."""


class WebhookCreate(Schema):
    name: str = Field(min_length=1, max_length=200)
    url: str = Field(min_length=1, max_length=2000)
    events: list[str] = Field(min_length=1, description="Event names, or `*` for every event.")
    enabled: bool = True


class WebhookUpdate(Schema):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    url: str | None = Field(default=None, min_length=1, max_length=2000)
    events: list[str] | None = Field(default=None, min_length=1)
    enabled: bool | None = Field(default=None, description="Turning a webhook back on resets its failure count.")


class WebhookView(Schema):
    webhook_id: str
    name: str
    url: str
    events: list[str]
    enabled: bool
    consecutive_failures: int
    disabled_reason: str | None = None
    created_at: datetime
    updated_at: datetime
    pending: int = Field(default=0, description="Deliveries waiting to be sent or retried.")
    last_delivery_at: datetime | None = None
    last_status: str | None = None


class WebhookWithSecret(WebhookView):
    secret: str = Field(description="Shown only now: use it to check `X-Weaver-Signature`.")


class DeliveryView(Schema):
    delivery_id: str
    webhook_id: str
    event: str
    event_id: str
    status: Literal["pending", "delivering", "delivered", "failed"]
    attempts: int
    next_attempt_at: datetime | None = None
    last_attempt_at: datetime | None = None
    last_status_code: int | None = None
    last_error: str | None = None
    created_at: datetime
    delivered_at: datetime | None = None
    payload: dict


class EventCatalog(Schema):
    events: list[str]


def sign(secret: str, timestamp: int, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()


def default_resolver(host: str, port: int) -> list[str]:
    return sorted({info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)})


class AddressGuard:
    """Refuses URLs whose host is (or resolves to) a non-public address, unless allowlisted."""

    def __init__(self, allowlist: str = "", resolver: Resolver | None = None) -> None:
        self.hosts: set[str] = set()
        self.networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
        for entry in (e.strip() for e in allowlist.split(",")):
            if not entry:
                continue
            try:
                self.networks.append(ipaddress.ip_network(entry, strict=False))
            except ValueError:
                self.hosts.add(entry.lower().rstrip("."))
        self.resolver = resolver or default_resolver

    def check(self, url: str) -> None:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise WebhookError("Use an http:// or https:// URL")
        if parts.username or parts.password:
            raise WebhookError("Put credentials in the receiver's check of the signature, not in the URL")
        host = parts.hostname.lower().rstrip(".")
        if host in self.hosts:
            return
        try:
            port = parts.port or (443 if parts.scheme == "https" else 80)
        except ValueError as exc:
            raise WebhookError("The URL's port isn't valid") from exc
        try:
            addresses = [host] if _is_ip(host) else self.resolver(host, port)
        except OSError as exc:
            raise WebhookError("The URL's host doesn't resolve") from exc
        if not addresses:
            raise WebhookError("The URL's host doesn't resolve")
        for address in addresses:
            ip = ipaddress.ip_address(address.split("%", 1)[0])
            if getattr(ip, "ipv4_mapped", None):
                ip = ip.ipv4_mapped
            if not ip.is_global and not any(ip in network for network in self.networks):
                raise WebhookError(f"{host} is a private or local address; add it to WEAVER_WEBHOOK_ALLOWLIST to allow it")


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


class WebhookService:
    def __init__(self, store: ContactStore, secret_box: Callable[[], SecretBox], reviews: ReviewQueueService, reminders: ReminderService, settings: Settings, *, transport: httpx.BaseTransport | None = None, resolver: Resolver | None = None, clock: Callable[[], datetime] | None = None) -> None:
        self.store = store
        self._secret_box = secret_box  # resolved lazily, like AuthService's
        self.reviews = reviews
        self.reminders = reminders
        self.disable_after = settings.webhook_disable_after
        self.guard = AddressGuard(settings.webhook_allowlist, resolver)
        self.transport = transport
        self.clock = clock or (lambda: datetime.now(UTC))

    @property
    def secret_box(self) -> SecretBox:
        return self._secret_box()

    # ------------------------------------------------------------------ configuration

    @staticmethod
    def _events(events: list[str]) -> list[str]:
        unknown = sorted(set(events) - {*outbox.EVENTS, "*"})
        if unknown:
            raise WebhookError(f"Unknown event(s): {', '.join(unknown)}")
        return ["*"] if "*" in events else [e for e in outbox.EVENTS if e in events]

    def _views(self, rows) -> list[WebhookView]:
        d = webhook_deliveries_table
        ids = [r["webhook_id"] for r in rows]
        with self.store.engine.connect() as connection:
            pending = dict(connection.execute(select(d.c.webhook_id, func.count()).where(d.c.webhook_id.in_(ids), d.c.status.in_(("pending", "delivering"))).group_by(d.c.webhook_id)).all()) if ids else {}
            last: dict[str, tuple] = {}
            for row in connection.execute(select(d.c.webhook_id, d.c.last_attempt_at, d.c.status).where(d.c.webhook_id.in_(ids), d.c.last_attempt_at.is_not(None)).order_by(d.c.last_attempt_at.desc())).all() if ids else []:
                last.setdefault(row.webhook_id, (row.last_attempt_at, row.status))
        return [WebhookView(webhook_id=r["webhook_id"], name=r["name"], url=r["url"], events=r["events_json"], enabled=r["enabled"], consecutive_failures=r["consecutive_failures"], disabled_reason=r["disabled_reason"], created_at=r["created_at"], updated_at=r["updated_at"], pending=pending.get(r["webhook_id"], 0), last_delivery_at=last.get(r["webhook_id"], (None, None))[0], last_status=last.get(r["webhook_id"], (None, None))[1]) for r in rows]

    def list(self) -> list[WebhookView]:
        with self.store.engine.connect() as connection:
            rows = connection.execute(select(webhooks_table).order_by(webhooks_table.c.created_at)).mappings().all()
        return self._views(rows)

    def _row(self, webhook_id: str):
        with self.store.engine.connect() as connection:
            row = connection.execute(select(webhooks_table).where(webhooks_table.c.webhook_id == webhook_id)).mappings().first()
        if row is None:
            raise LookupError(f"Webhook not found: {webhook_id}")
        return row

    def get(self, webhook_id: str) -> WebhookView:
        return self._views([self._row(webhook_id)])[0]

    def create(self, body: WebhookCreate, actor: str) -> WebhookWithSecret:
        self.guard.check(body.url)
        events = self._events(body.events)
        secret = SECRET_PREFIX + secrets.token_urlsafe(32)
        now = self.clock()
        webhook_id = str(uuid4())
        with self.store._connect() as connection:
            connection.execute(webhooks_table.insert().values(webhook_id=webhook_id, name=body.name.strip(), url=body.url.strip(), events_json=events, secret=self.secret_box.encrypt(secret), enabled=body.enabled, consecutive_failures=0, created_at=now, updated_at=now, created_by=actor))
        return WebhookWithSecret(**self.get(webhook_id).model_dump(), secret=secret)

    def update(self, webhook_id: str, body: WebhookUpdate) -> WebhookView:
        self._row(webhook_id)
        values: dict = {"updated_at": self.clock()}
        if body.name is not None:
            values["name"] = body.name.strip()
        if body.url is not None:
            self.guard.check(body.url)
            values["url"] = body.url.strip()
        if body.events is not None:
            values["events_json"] = self._events(body.events)
        if body.enabled is not None:
            values["enabled"] = body.enabled
            if body.enabled:
                values |= {"consecutive_failures": 0, "disabled_reason": None}
        with self.store._connect() as connection:
            connection.execute(update(webhooks_table).where(webhooks_table.c.webhook_id == webhook_id).values(**values))
            if body.enabled:  # what waited while it was off goes out on the next tick
                d = webhook_deliveries_table
                connection.execute(update(d).where(d.c.webhook_id == webhook_id, d.c.status == "pending").values(next_attempt_at=values["updated_at"]))
        return self.get(webhook_id)

    def rotate_secret(self, webhook_id: str) -> WebhookWithSecret:
        self._row(webhook_id)
        secret = SECRET_PREFIX + secrets.token_urlsafe(32)
        with self.store._connect() as connection:
            connection.execute(update(webhooks_table).where(webhooks_table.c.webhook_id == webhook_id).values(secret=self.secret_box.encrypt(secret), updated_at=self.clock()))
        return WebhookWithSecret(**self.get(webhook_id).model_dump(), secret=secret)

    def delete(self, webhook_id: str) -> None:
        self._row(webhook_id)
        with self.store._connect() as connection:
            connection.execute(delete(webhook_deliveries_table).where(webhook_deliveries_table.c.webhook_id == webhook_id))
            connection.execute(delete(webhooks_table).where(webhooks_table.c.webhook_id == webhook_id))

    # ------------------------------------------------------------------ deliveries

    @staticmethod
    def _delivery(row) -> DeliveryView:
        return DeliveryView(delivery_id=row["delivery_id"], webhook_id=row["webhook_id"], event=row["event"], event_id=row["event_id"], status=row["status"], attempts=row["attempts"], next_attempt_at=row["next_attempt_at"] if row["status"] == "pending" else None, last_attempt_at=row["last_attempt_at"], last_status_code=row["last_status_code"], last_error=row["last_error"], created_at=row["created_at"], delivered_at=row["delivered_at"], payload=row["payload_json"])

    def deliveries(self, webhook_id: str, limit: int = 50) -> list[DeliveryView]:
        self._row(webhook_id)
        d = webhook_deliveries_table
        with self.store.engine.connect() as connection:
            rows = connection.execute(select(d).where(d.c.webhook_id == webhook_id).order_by(d.c.created_at.desc(), d.c.delivery_id).limit(limit)).mappings().all()
        return [self._delivery(r) for r in rows]

    def _get_delivery(self, delivery_id: str):
        d = webhook_deliveries_table
        with self.store.engine.connect() as connection:
            row = connection.execute(select(d).where(d.c.delivery_id == delivery_id)).mappings().first()
        if row is None:
            raise LookupError(f"Delivery not found: {delivery_id}")
        return row

    def _enqueue(self, webhook_id: str, event: str, payload: dict) -> str:
        now = self.clock()
        delivery_id = str(uuid4())
        with self.store._connect() as connection:
            connection.execute(webhook_deliveries_table.insert().values(delivery_id=delivery_id, webhook_id=webhook_id, event=event, event_id=payload["id"], payload_json=payload, status="pending", attempts=0, next_attempt_at=now, created_at=now))
        return delivery_id

    def test(self, webhook_id: str) -> DeliveryView:
        """Send a `ping` now (even to a disabled webhook) and return how it went."""
        row = self._row(webhook_id)
        delivery_id = self._enqueue(webhook_id, outbox.PING, outbox.envelope(outbox.PING, {"webhook_id": webhook_id, "name": row["name"]}, when=self.clock()))
        self._attempt(delivery_id, count_failures=False)
        return self._delivery(self._get_delivery(delivery_id))

    def redeliver(self, delivery_id: str) -> DeliveryView:
        """Send an earlier delivery's event again, now, as a new delivery (the event `id` is kept,
        so a receiver can tell it's the same event)."""
        old = self._get_delivery(delivery_id)
        self._row(old["webhook_id"])
        new_id = self._enqueue(old["webhook_id"], old["event"], old["payload_json"])
        self._attempt(new_id, count_failures=False)
        return self._delivery(self._get_delivery(new_id))

    # ------------------------------------------------------------------ the worker

    def run(self) -> int:
        """One scheduler tick: queue newly due reminders, send what's due, prune old rows.
        Returns how many deliveries were attempted."""
        now = self.clock()
        self._queue_due_reminders(now)
        d = webhook_deliveries_table
        ready = (d.c.status == "pending") & (d.c.next_attempt_at <= now)
        stale = (d.c.status == "delivering") & (d.c.lease_until < now)
        with self.store.engine.connect() as connection:
            ids = list(connection.execute(select(d.c.delivery_id).where(ready | stale).order_by(d.c.next_attempt_at, d.c.created_at).limit(BATCH)).scalars())
        attempted = sum(self._attempt(delivery_id) for delivery_id in ids)
        with self.store._connect() as connection:
            connection.execute(delete(d).where(d.c.status.in_(("delivered", "failed")), d.c.created_at < now - KEEP_FOR))
        return attempted

    def _queue_due_reminders(self, now: datetime) -> None:
        w = webhooks_table
        with self.store.engine.connect() as connection:
            hooks = [r for r in connection.execute(select(w.c.events_json).where(w.c.enabled.is_(True))).scalars() if outbox.subscribed(r or [], "reminder.due")]
        if not hooks:
            return
        for reminder in self.reminders.list(state="open", due_before=now):
            due = max(reminder.due_at, reminder.snoozed_until) if reminder.snoozed_until else reminder.due_at
            if due > now or due < now - REMINDER_STALE_AFTER:
                continue
            with self.store._connect() as connection:
                outbox.emit(connection, "reminder.due", {"reminder_id": reminder.reminder_id, "contact_id": reminder.contact_id, "message": reminder.message, "due_at": due.isoformat()}, dedupe_key=f"reminder.due|{reminder.reminder_id}|{due.isoformat()}", not_before=due)

    def _claim(self, delivery_id: str, now: datetime):
        d = webhook_deliveries_table
        claimable = ((d.c.status == "pending") & (d.c.next_attempt_at <= now)) | ((d.c.status == "delivering") & (d.c.lease_until < now))
        with self.store._connect() as connection:
            if connection.execute(update(d).where(d.c.delivery_id == delivery_id, claimable).values(status="delivering", lease_until=now + LEASE)).rowcount != 1:
                return None
            return connection.execute(select(d).where(d.c.delivery_id == delivery_id)).mappings().first()

    def _attempt(self, delivery_id: str, *, count_failures: bool = True) -> bool:
        now = self.clock()
        row = self._claim(delivery_id, now)
        if row is None:
            return False  # another worker has it, or it isn't due
        with self.store.engine.connect() as connection:
            hook = connection.execute(select(webhooks_table).where(webhooks_table.c.webhook_id == row["webhook_id"])).mappings().first()
        if hook is None:
            return False
        if not hook["enabled"] and row["event"] != outbox.PING and count_failures:
            # Turned off since it was queued: keep it for when it's turned back on.
            with self.store._connect() as connection:
                connection.execute(update(webhook_deliveries_table).where(webhook_deliveries_table.c.delivery_id == delivery_id).values(status="pending", lease_until=None, next_attempt_at=now + BACKOFF_CAP))
            return False
        code, error = self._send(hook, row, now)
        self._record(hook, row, now, code, error, count_failures=count_failures)
        return True

    def _send(self, hook, row, now: datetime) -> tuple[int | None, str | None]:
        try:
            self.guard.check(hook["url"])
        except WebhookError as exc:
            return None, str(exc)
        body = json.dumps(row["payload_json"], separators=(",", ":"), sort_keys=True).encode()
        timestamp = int(now.timestamp())
        try:
            secret = self.secret_box.decrypt(hook["secret"])
        except ValueError:
            return None, "The webhook's secret can't be decrypted (WEAVER_SECRET_KEY changed?); rotate it"
        headers = {"Content-Type": "application/json", "User-Agent": "Weaver-Webhooks/1", "X-Weaver-Event": row["event"], "X-Weaver-Delivery": row["delivery_id"], "X-Weaver-Timestamp": str(timestamp), "X-Weaver-Signature": sign(secret, timestamp, body)}
        try:
            with httpx.Client(transport=self.transport, timeout=TIMEOUT, follow_redirects=False) as client:
                response = client.post(hook["url"], content=body, headers=headers)
        except httpx.HTTPError as exc:
            return None, type(exc).__name__
        if 200 <= response.status_code < 300:
            return response.status_code, None
        return response.status_code, f"HTTP {response.status_code}"

    def _record(self, hook, row, now: datetime, code: int | None, error: str | None, *, count_failures: bool) -> None:
        d, w = webhook_deliveries_table, webhooks_table
        attempts = row["attempts"] + 1
        values = {"attempts": attempts, "last_attempt_at": now, "last_status_code": code, "last_error": error, "lease_until": None}
        if error is None:
            values |= {"status": "delivered", "delivered_at": now}
        elif attempts >= MAX_ATTEMPTS or row["event"] == outbox.PING or not count_failures:
            values |= {"status": "failed"}
        else:
            values |= {"status": "pending", "next_attempt_at": now + min(BACKOFF_BASE * 2 ** (attempts - 1), BACKOFF_CAP)}
        disabled = False
        with self.store._connect() as connection:
            connection.execute(update(d).where(d.c.delivery_id == row["delivery_id"]).values(**values))
            if error is None:
                connection.execute(update(w).where(w.c.webhook_id == hook["webhook_id"]).values(consecutive_failures=0))
            elif count_failures:
                failures = connection.execute(update(w).where(w.c.webhook_id == hook["webhook_id"]).values(consecutive_failures=w.c.consecutive_failures + 1).returning(w.c.consecutive_failures)).scalar_one()
                if failures >= self.disable_after and hook["enabled"]:
                    reason = f"Turned off after {failures} failed deliveries in a row (last: {error})"
                    disabled = connection.execute(update(w).where(w.c.webhook_id == hook["webhook_id"], w.c.enabled.is_(True)).values(enabled=False, disabled_reason=reason, updated_at=now)).rowcount == 1
        logger.info("webhook_delivery webhook_id=%s delivery_id=%s event=%s status=%s code=%s", hook["webhook_id"], row["delivery_id"], row["event"], values["status"], code)
        if disabled:
            logger.warning("webhook_disabled webhook_id=%s", hook["webhook_id"])
            self._open_review(hook, error or "")

    def _open_review(self, hook, error: str) -> None:
        existing = next((r for r in self.store.list_reviews("open") if r.review_type == "sync_failure" and r.payload.get("webhook_id") == hook["webhook_id"]), None)
        reason = f"Webhook “{hook['name']}” was turned off after {self.disable_after} failed deliveries in a row ({error}). Fix the receiver, then turn it back on under Access → Webhooks; queued events are kept."
        if existing:
            existing.reason = reason
            existing.updated_at = self.clock()
            self.store.upsert_review(existing)
        else:
            self.reviews.enqueue(review_type="sync_failure", reason=reason, payload={"webhook_id": hook["webhook_id"], "webhook_name": hook["name"], "last_error": error})
