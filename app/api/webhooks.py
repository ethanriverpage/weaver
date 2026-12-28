"""Webhooks: admin-only configuration, test sends, deliveries and redelivery."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from app.api.deps import AdminPrincipal, ServicesDep, require_admin
from app.core.webhook_outbox import EVENTS
from app.services.webhooks import (
    DeliveryView,
    EventCatalog,
    WebhookCreate,
    WebhookError,
    WebhookUpdate,
    WebhookView,
    WebhookWithSecret,
)

router = APIRouter(prefix="/admin/webhooks", tags=["webhooks"], dependencies=[Depends(require_admin)])


def _errors(fn):
    try:
        return fn()
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except WebhookError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/events", response_model=EventCatalog)
def events() -> EventCatalog:
    """The events a webhook can subscribe to (`*` subscribes to all of them)."""
    return EventCatalog(events=list(EVENTS))


@router.get("", response_model=list[WebhookView])
def list_webhooks(svc: ServicesDep) -> list[WebhookView]:
    return svc.webhooks.list()


@router.post("", response_model=WebhookWithSecret, status_code=201)
def create_webhook(body: WebhookCreate, svc: ServicesDep, principal: AdminPrincipal) -> WebhookWithSecret:
    """Create a webhook. The signing secret is in this response only."""
    return _errors(lambda: svc.webhooks.create(body, principal.username))


@router.patch("/{webhook_id}", response_model=WebhookView)
def update_webhook(webhook_id: str, body: WebhookUpdate, svc: ServicesDep) -> WebhookView:
    return _errors(lambda: svc.webhooks.update(webhook_id, body))


@router.delete("/{webhook_id}", status_code=204)
def delete_webhook(webhook_id: str, svc: ServicesDep) -> Response:
    """Remove a webhook and its delivery history (no contact data is touched)."""
    _errors(lambda: svc.webhooks.delete(webhook_id))
    return Response(status_code=204)


@router.post("/{webhook_id}/rotate-secret", response_model=WebhookWithSecret)
def rotate_secret(webhook_id: str, svc: ServicesDep) -> WebhookWithSecret:
    """A new signing secret, in this response only; the old one stops working now."""
    return _errors(lambda: svc.webhooks.rotate_secret(webhook_id))


@router.post("/{webhook_id}/test", response_model=DeliveryView)
def test_webhook(webhook_id: str, svc: ServicesDep) -> DeliveryView:
    """Send a `ping` event now and report the result. It doesn't count toward turning the webhook off."""
    return _errors(lambda: svc.webhooks.test(webhook_id))


@router.get("/{webhook_id}/deliveries", response_model=list[DeliveryView])
def deliveries(webhook_id: str, svc: ServicesDep, limit: int = Query(default=50, ge=1, le=200)) -> list[DeliveryView]:
    """Recent deliveries, newest first (kept for 30 days)."""
    return _errors(lambda: svc.webhooks.deliveries(webhook_id, limit))


@router.post("/deliveries/{delivery_id}/redeliver", response_model=DeliveryView)
def redeliver(delivery_id: str, svc: ServicesDep) -> DeliveryView:
    """Send a delivery's event again now, as a new delivery with the same event `id`."""
    return _errors(lambda: svc.webhooks.redeliver(delivery_id))
