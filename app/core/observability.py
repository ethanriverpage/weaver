"""Structured logging with request IDs, and Prometheus metrics.

- Every log line is one JSON object (`WEAVER_LOG_FORMAT=json`, the default outside local/test)
  carrying the request ID of the request it belongs to.
- The request-ID middleware accepts a sane incoming `X-Request-ID` (from the reverse proxy) or
  makes one, returns it on the response, and logs one access line per request: method, route
  template, status, duration. Never query strings or bodies (tokens and delta links live there).
- `/metrics` (read scope) serves Prometheus text: HTTP and CardDAV request counters and latency
  from this process, and contacts, reviews, sync jobs and sync runs from the database.
"""

from __future__ import annotations

import contextvars
import json
import logging
import re
import time
import uuid
from datetime import UTC, datetime

from prometheus_client import CollectorRegistry, Counter, Histogram
from prometheus_client.core import GaugeMetricFamily
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.change_context import begin_request, end_request

request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar("weaver_request_id", default=None)
access_log = logging.getLogger("weaver.access")
_REQUEST_ID = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")
_STANDARD = set(vars(logging.LogRecord("", 0, "", 0, "", (), None))) | {"message", "asctime", "request_id", "color_message"}
_configured = False


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {"ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"), "level": record.levelname.lower(), "logger": record.name, "message": record.getMessage()}
        if getattr(record, "request_id", None):
            entry["request_id"] = record.request_id
        entry.update({k: v for k, v in vars(record).items() if k not in _STANDARD and not k.startswith("_")})
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str, ensure_ascii=False)


class RequestIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_var.get()
        return True


def configure_logging(log_format: str, level: str = "INFO") -> None:
    """Install Weaver's handler on the root logger, once per process. Uvicorn's own loggers are
    routed through it too, and its access log is replaced by Weaver's."""
    global _configured
    if _configured:
        return
    _configured = True
    handler = logging.StreamHandler()
    handler.addFilter(RequestIdFilter())
    handler.setFormatter(JsonFormatter() if log_format == "json" else logging.Formatter("%(asctime)s %(levelname)s %(name)s [%(request_id)s] %(message)s"))
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level.upper())
    for name in ("uvicorn", "uvicorn.error"):
        logging.getLogger(name).handlers = []
        logging.getLogger(name).propagate = True
    logging.getLogger("uvicorn.access").disabled = True
    logging.getLogger("httpx").setLevel(logging.WARNING)  # its request lines include query strings


class Metrics:
    """One registry per app, so test apps don't collide."""

    def __init__(self) -> None:
        self.registry = CollectorRegistry()
        self.requests = Counter("weaver_http_requests", "HTTP requests by route template", ["method", "route", "status"], registry=self.registry)
        self.latency = Histogram("weaver_http_request_duration_seconds", "HTTP request latency", ["method", "route"], buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10), registry=self.registry)
        self.carddav = Counter("weaver_carddav_requests", "CardDAV requests by method and status", ["method", "status"], registry=self.registry)

    def add_store(self, store) -> None:
        self.registry.register(StoreCollector(store))


class StoreCollector:
    """Gauges read from the database at scrape time."""

    def __init__(self, store) -> None:
        self.store = store

    def collect(self):
        snapshot = self.store.metrics_snapshot(datetime.now(UTC))
        contacts = GaugeMetricFamily("weaver_contacts", "Contacts by retention state", labels=["state"])
        for state, value in snapshot["contacts"].items():
            contacts.add_metric([state], value)
        yield contacts
        reviews = GaugeMetricFamily("weaver_reviews_open", "Open reviews by type", labels=["type"])
        for kind, value in snapshot["reviews_open"].items():
            reviews.add_metric([kind], value)
        yield reviews
        jobs = GaugeMetricFamily("weaver_sync_jobs", "Sync jobs by state (due = the queue waiting to run)", labels=["state"])
        for state, value in snapshot["jobs"].items():
            jobs.add_metric([state], value)
        yield jobs
        runs = GaugeMetricFamily("weaver_sync_runs", "Sync runs recorded, by source, direction and status", labels=["source", "direction", "status"])
        for (source, direction, status), value in snapshot["runs"].items():
            runs.add_metric([source, direction, status], value)
        yield runs
        last = GaugeMetricFamily("weaver_sync_last_success_timestamp_seconds", "When each source last completed a sync run", labels=["source", "direction"])
        for (source, direction), when in snapshot["last_success"].items():
            last.add_metric([source, direction], when.timestamp())
        yield last
        yield GaugeMetricFamily("weaver_sync_change_counter", "The CardDAV change counter", value=snapshot["change_counter"])


class RequestContextMiddleware:
    """Request IDs, access logging and request metrics (pure ASGI, so streaming isn't buffered)."""

    def __init__(self, app: ASGIApp, metrics: Metrics) -> None:
        self.app = app
        self.metrics = metrics

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        incoming = dict(scope.get("headers") or []).get(b"x-request-id", b"").decode("latin-1")
        request_id = incoming if _REQUEST_ID.match(incoming) else uuid.uuid4().hex
        token = request_id_var.set(request_id)
        change = begin_request()
        started = time.perf_counter()
        status = 500

        async def send_with_id(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message.setdefault("headers", [])
                message["headers"] = [*message["headers"], (b"x-request-id", request_id.encode())]
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        finally:
            elapsed = time.perf_counter() - started
            route = getattr(scope.get("route"), "path", None) or "unmatched"
            method = scope["method"]
            self.metrics.requests.labels(method, route, str(status)).inc()
            self.metrics.latency.labels(method, route).observe(elapsed)
            if route.startswith(("/carddav", "/.well-known/carddav")):
                self.metrics.carddav.labels(method, str(status)).inc()
            access_log.info("%s %s %d %.1fms", method, route, status, elapsed * 1000, extra={"method": method, "route": route, "status": status, "duration_ms": round(elapsed * 1000, 1)})
            end_request(change)
            request_id_var.reset(token)
