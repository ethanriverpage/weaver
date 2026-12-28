"""Webhooks — the outbox, signing, retries, auto-disable, SSRF checks and the admin API."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from app.core.storage import ContactStore
from app.db.tables import webhook_deliveries_table
from app.services.webhooks import MAX_ATTEMPTS, AddressGuard, WebhookError
from tests.helpers import api_client, import_vcard

PUBLIC = "93.184.216.34"


def vcard(uid: str, fn: str, extra: str = "") -> str:
    first, last = fn.split()[0], fn.split()[-1]
    return "\r\n".join(line for line in ["BEGIN:VCARD", "VERSION:3.0", f"UID:{uid}", f"FN:{fn}", f"N:{last};{first};;;", *extra.splitlines(), "END:VCARD"] if line) + "\r\n"


class Receiver:
    """A fake endpoint: records requests and answers with the next queued status (default 200)."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.statuses: list[int] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.statuses.pop(0) if self.statuses else 200)

    def events(self) -> list[str]:
        return [json.loads(r.content)["event"] for r in self.requests]


class Clock:
    def __init__(self) -> None:
        self.now = datetime.now(UTC) + timedelta(seconds=1)  # queued rows use the real time

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def hooks(services):
    receiver, clock = Receiver(), Clock()
    services.webhooks.transport = httpx.MockTransport(receiver)
    services.webhooks.guard = AddressGuard("", resolver=lambda host, port: [PUBLIC])
    services.webhooks.clock = clock
    return services.webhooks, receiver, clock


def create(client, events=("*",), url="https://hooks.example/weaver", name="n8n") -> dict:
    response = client.post("/admin/webhooks", json={"name": name, "url": url, "events": list(events)})
    assert response.status_code == 201, response.text
    return response.json()


def outbox(store: ContactStore) -> list[dict]:
    with store.engine.connect() as connection:
        return [dict(r) for r in connection.execute(select(webhook_deliveries_table).order_by(webhook_deliveries_table.c.created_at)).mappings()]


def test_events_are_queued_with_the_change_and_signed_when_sent(app, services, hooks):
    svc, receiver, _ = hooks
    client = api_client(app)
    created = create(client, events=["contact.created", "contact.updated", "contact.merged", "interaction.logged", "journal.created"])
    assert created["secret"].startswith("whsec_") and "secret" not in client.get("/admin/webhooks").json()[0]

    ada = import_vcard(services, vcard("ada", "Ada Lovelace"))
    import_vcard(services, vcard("ada", "Ada Lovelace"))  # the same card again: nothing changed, no event
    import_vcard(services, vcard("ada", "Ada Lovelace", "NOTE:Mathematician"))
    zoe = import_vcard(services, vcard("zoe", "Zoe Ng"))
    assert client.post(f"/contacts/{ada.contact_id}/interactions", json={"summary": "Private notes.", "title": "Coffee"}).status_code == 201
    assert client.post("/journal", json={"body": "Secret thoughts.", "contact_ids": [ada.contact_id]}).status_code == 201
    merged = client.post("/contacts/merge", json={"contact_ids": [ada.contact_id, zoe.contact_id]}).json()
    assert [row["event"] for row in outbox(services.store)] == ["contact.created", "contact.updated", "contact.created", "interaction.logged", "journal.created", "contact.merged"]

    assert svc.run() == 6
    assert receiver.events() == ["contact.created", "contact.updated", "contact.created", "interaction.logged", "journal.created", "contact.merged"]
    request = receiver.requests[3]
    body = json.loads(request.content)
    assert body["data"]["title"] == "Coffee" and "summary" not in body["data"] and "Private notes" not in request.content.decode()
    assert "Secret thoughts" not in receiver.requests[4].content.decode()
    assert json.loads(receiver.requests[5].content)["data"]["contact_id"] == merged["contact_id"]
    timestamp = request.headers["X-Weaver-Timestamp"]
    expected = "sha256=" + hmac.new(created["secret"].encode(), f"{timestamp}.".encode() + request.content, hashlib.sha256).hexdigest()
    assert request.headers["X-Weaver-Signature"] == expected and request.headers["X-Weaver-Event"] == "interaction.logged"
    assert {row["status"] for row in outbox(services.store)} == {"delivered"}
    assert svc.run() == 0  # nothing left


def test_subscriptions_deletes_and_reviews(app, services, hooks):
    svc, receiver, _ = hooks
    client = api_client(app)
    create(client, events=["contact.deleted", "review.opened"])
    ada = import_vcard(services, vcard("ada", "Ada Lovelace"))
    assert client.delete(f"/contacts/{ada.contact_id}").status_code == 200
    services.reviews.enqueue(review_type="conflict", reason="A test review")
    svc.run()
    assert receiver.events() == ["contact.deleted", "review.opened"]
    assert json.loads(receiver.requests[1].content)["data"]["reason"] == "A test review"
    assert client.post("/admin/webhooks", json={"name": "x", "url": "https://hooks.example/", "events": ["contact.exploded"]}).status_code == 422


def test_a_rolled_back_change_queues_nothing(app, services, hooks):
    create(api_client(app))
    with pytest.raises(RuntimeError), services.store._connect() as connection:
        from app.core import webhook_outbox

        webhook_outbox.emit(connection, "contact.created", {"contact_id": "x"})
        raise RuntimeError("the write failed")
    assert outbox(services.store) == []


def test_retries_back_off_then_give_up(app, services, hooks):
    svc, receiver, clock = hooks
    client = api_client(app)
    hook = create(client)
    services.webhooks.disable_after = 100
    import_vcard(services, vcard("ada", "Ada Lovelace"))
    receiver.statuses = [500] * MAX_ATTEMPTS
    svc.run()
    row = outbox(services.store)[0]
    assert (row["status"], row["attempts"], row["last_status_code"]) == ("pending", 1, 500)
    assert row["next_attempt_at"] == clock.now + timedelta(seconds=30)
    assert svc.run() == 0  # not due yet
    clock.now += timedelta(seconds=30)
    svc.run()
    assert outbox(services.store)[0]["next_attempt_at"] == clock.now + timedelta(seconds=60)
    for _ in range(MAX_ATTEMPTS):
        clock.now += timedelta(hours=7)
        svc.run()
    row = outbox(services.store)[0]
    assert (row["status"], row["attempts"]) == ("failed", MAX_ATTEMPTS)
    # A redelivery is a new delivery of the same event, sent now.
    receiver.statuses = []
    again = client.post(f"/admin/webhooks/deliveries/{row['delivery_id']}/redeliver").json()
    assert again["status"] == "delivered" and again["event_id"] == row["event_id"] and again["delivery_id"] != row["delivery_id"]
    assert [d["status"] for d in client.get(f"/admin/webhooks/{hook['webhook_id']}/deliveries").json()] == ["delivered", "failed"]


def test_turned_off_after_repeated_failures_with_one_review(app, services, hooks):
    svc, receiver, clock = hooks
    client = api_client(app)
    hook = create(client)
    services.webhooks.disable_after = 3
    for i in range(3):
        import_vcard(services, vcard(f"c{i}", f"Person Number{i}"))
    receiver.statuses = [503] * 3
    svc.run()
    view = client.get("/admin/webhooks").json()[0]
    assert not view["enabled"] and view["consecutive_failures"] == 3 and "3 failed deliveries" in view["disabled_reason"]
    reviews = [r for r in services.store.list_reviews("open") if r.payload.get("webhook_id") == hook["webhook_id"]]
    assert len(reviews) == 1 and reviews[0].review_type == "sync_failure"
    # While it's off, nothing new is queued for it and nothing is sent.
    import_vcard(services, vcard("c9", "Person Later"))
    clock.now += timedelta(hours=1)
    sent = len(receiver.requests)
    svc.run()
    assert len(receiver.requests) == sent and len(outbox(services.store)) == 3
    # Turning it back on resets the count and sends what waited.
    turned_on = client.patch(f"/admin/webhooks/{hook['webhook_id']}", json={"enabled": True}).json()
    assert turned_on["enabled"] and turned_on["consecutive_failures"] == 0 and turned_on["disabled_reason"] is None
    svc.run()
    assert {row["status"] for row in outbox(services.store)} == {"delivered"}


def test_test_send_and_secret_rotation(app, services, hooks):
    svc, receiver, _ = hooks
    client = api_client(app)
    hook = create(client)
    ping = client.post(f"/admin/webhooks/{hook['webhook_id']}/test").json()
    assert ping["event"] == "ping" and ping["status"] == "delivered" and ping["last_status_code"] == 200
    receiver.statuses = [404]
    failed = client.post(f"/admin/webhooks/{hook['webhook_id']}/test").json()
    assert failed["status"] == "failed" and failed["last_error"] == "HTTP 404"
    assert client.get("/admin/webhooks").json()[0]["consecutive_failures"] == 0  # a test doesn't count
    rotated = client.post(f"/admin/webhooks/{hook['webhook_id']}/rotate-secret").json()
    assert rotated["secret"] != hook["secret"]
    client.post(f"/admin/webhooks/{hook['webhook_id']}/test")
    request = receiver.requests[-1]
    ts = request.headers["X-Weaver-Timestamp"]
    assert request.headers["X-Weaver-Signature"] == "sha256=" + hmac.new(rotated["secret"].encode(), f"{ts}.".encode() + request.content, hashlib.sha256).hexdigest()
    assert client.delete(f"/admin/webhooks/{hook['webhook_id']}").status_code == 204
    assert client.get("/admin/webhooks").json() == [] and outbox(services.store) == []


def test_reminders_due_are_sent_once(app, services, hooks):
    svc, receiver, clock = hooks
    client = api_client(app)
    client.post("/reminders", json={"message": "Came due before the webhook existed", "due_at": (clock.now - timedelta(minutes=5)).isoformat()})
    create(client, events=["reminder.due"])
    client.post("/reminders", json={"message": "Call about the Engine", "due_at": (clock.now + timedelta(minutes=1)).isoformat()})
    svc.run()
    assert receiver.events() == []  # not due yet, and the older one predates the webhook
    clock.now += timedelta(minutes=2)
    svc.run()
    svc.run()
    assert receiver.events() == ["reminder.due"]
    assert json.loads(receiver.requests[0].content)["data"]["message"] == "Call about the Engine"


def test_private_addresses_are_refused_unless_allowlisted(app, services, hooks):
    client = api_client(app)
    for url in ("http://127.0.0.1:5678/hook", "http://10.1.2.3/hook", "http://[::1]/hook", "http://169.254.169.254/latest", "ftp://hooks.example/", "https://user:pw@hooks.example/"):
        assert client.post("/admin/webhooks", json={"name": "x", "url": url, "events": ["*"]}).status_code == 422, url
    lan = AddressGuard("10.0.0.0/8, n8n.lan", resolver=lambda host, port: {"n8n.lan": ["192.168.1.5"], "sneaky.example": ["10.0.0.7", PUBLIC]}.get(host, [PUBLIC]))
    lan.check("http://10.1.2.3:5678/hook")
    lan.check("http://n8n.lan/hook")  # an allowlisted name
    lan.check("https://sneaky.example/")  # 10/8 is allowlisted
    with pytest.raises(WebhookError):
        AddressGuard("", resolver=lambda host, port: ["10.0.0.7", PUBLIC]).check("https://sneaky.example/")  # any private address refuses
    with pytest.raises(WebhookError):
        lan.check("http://192.168.9.9/")
    # Checked again at send time: a host that now resolves privately fails the delivery.
    svc, receiver, _ = hooks
    create(client)
    svc.guard = AddressGuard("", resolver=lambda host, port: ["192.168.1.1"])
    import_vcard(services, vcard("ada", "Ada Lovelace"))
    svc.run()
    assert receiver.requests == [] and "private or local" in outbox(services.store)[0]["last_error"]


def test_webhooks_need_the_admin_scope(app):
    reader = api_client(app, scopes=("read", "write"))
    assert reader.get("/admin/webhooks").status_code == 403
