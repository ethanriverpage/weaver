"""Application factory.

Run with `uvicorn --factory app.main:create_app` (configuration from WEAVER_* environment
variables). Tests call `create_app(settings, services=...)` directly.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Response
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from app.api import (
    activity,
    admin,
    agent,
    auth,
    backups,
    carddav,
    contacts,
    dates,
    integrations,
    relationships,
    reminders,
    webhooks,
)
from app.api.deps import require_read
from app.core.config import Settings, get_settings, validate_for_startup
from app.core.container import Services, build_services
from app.core.observability import Metrics, RequestContextMiddleware, configure_logging
from app.db.migrate import ensure_schema
from app.services.sync.scheduler import Scheduler
from app.web import router as web_router

logger = logging.getLogger("weaver")


def create_app(settings: Settings | None = None, services: Services | None = None) -> FastAPI:
    settings = settings or (services.settings if services else get_settings())
    if settings.environment != "test" or settings.log_format:
        configure_logging(settings.effective_log_format, settings.log_level)
    for warning in validate_for_startup(settings):  # raises ConfigurationError for unsafe production config
        logger.warning(warning)
    owns_services = services is None
    # Built eagerly: creating the engine doesn't touch the database, and handlers can rely on
    # app.state.services even when the lifespan hasn't run (e.g. a TestClient used without `with`).
    resolved = services or build_services(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if settings.auto_migrate:
            revision = ensure_schema(settings.database_url)
            logger.info("weaver_schema_ready revision=%s", revision)
        resolved.auth.bootstrap_defaults()
        resolved.profile_backfill.run()  # once, before any export
        scheduler = Scheduler(resolved.sync_jobs, settings.scheduler_tick_seconds, notifier=resolved.notifier, webhooks=resolved.webhooks) if settings.scheduler_enabled else None
        for warning in resolved.notifier.warnings:
            logger.warning(warning)
        logger.info("weaver_notify channels=%s", ",".join(c.name for c in resolved.notifier.channels) or "none")
        app.state.scheduler = scheduler
        if scheduler:
            scheduler.start()
        logger.info("weaver_startup environment=%s scheduler=%s", settings.environment, "on" if scheduler else "off")
        try:
            yield
        finally:
            if scheduler:
                await scheduler.stop()
            if owns_services:
                resolved.store.dispose()

    # Interactive API docs only in development; elsewhere the schema is reachable only with credentials.
    docs = settings.is_development
    app = FastAPI(title="Weaver", version="0.4.0", lifespan=lifespan, docs_url="/docs" if docs else None, redoc_url=None, openapi_url="/openapi.json" if docs else None)
    app.state.services = resolved
    metrics = Metrics()
    metrics.add_store(resolved.store)
    app.state.metrics = metrics
    app.add_middleware(RequestContextMiddleware, metrics=metrics)
    app.include_router(auth.router)
    app.include_router(backups.router)  # before contacts: /export/weaver, not /export/{target}
    app.include_router(contacts.read_router)
    app.include_router(contacts.write_router)
    app.include_router(activity.read_router)
    app.include_router(activity.write_router)
    app.include_router(reminders.read_router)
    app.include_router(reminders.write_router)
    app.include_router(relationships.read_router)
    app.include_router(relationships.write_router)
    app.include_router(webhooks.router)
    app.include_router(dates.read_router)
    app.include_router(dates.feed_router)
    app.include_router(carddav.router)
    app.include_router(admin.router)
    app.include_router(agent.read_router)
    app.include_router(agent.write_router)
    app.include_router(integrations.router)
    app.include_router(integrations.callback_router)
    app.include_router(integrations.google_router)
    app.include_router(integrations.google_callback_router)
    app.include_router(web_router)

    @app.get("/health", tags=["ops"])
    def health() -> dict[str, str]:
        """Unauthenticated liveness probe. Deliberately reveals nothing about the data."""
        return {"status": "ok"}

    @app.get("/metrics", tags=["ops"], dependencies=[Depends(require_read)], response_class=PlainTextResponse)
    def prometheus_metrics() -> Response:
        """Prometheus metrics (scrape with an API token that has the read scope)."""
        return Response(generate_latest(metrics.registry), media_type=CONTENT_TYPE_LATEST)

    return app


if __name__ == "__main__":  # pragma: no cover
    import uvicorn

    uvicorn.run("app.main:create_app", factory=True, host="0.0.0.0", port=8000)
