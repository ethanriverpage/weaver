"""Request IDs, structured logs, Prometheus metrics."""

from __future__ import annotations

import json
import logging

from fastapi.testclient import TestClient

from app.core.observability import JsonFormatter, RequestIdFilter, request_id_var
from tests.helpers import api_client, bearer_headers, carddav_headers, import_vcard

CARD = "BEGIN:VCARD\r\nVERSION:3.0\r\nUID:m1\r\nFN:Ada Lovelace\r\nN:Lovelace;Ada;;;\r\nEND:VCARD\r\n"


def test_request_ids_are_echoed_or_generated(app):
    client = TestClient(app)
    assert client.get("/health", headers={"X-Request-ID": "proxy-abc-123"}).headers["x-request-id"] == "proxy-abc-123"
    generated = client.get("/health", headers={"X-Request-ID": "bad id\nwith newline"}).headers["x-request-id"]
    assert len(generated) == 32 and generated.isalnum()


def test_access_log_has_route_templates_not_query_strings(app, caplog):
    client = api_client(app)
    with caplog.at_level(logging.INFO, logger="weaver.access"):
        client.get("/contacts/abc123", params={"secret": "s3cr3t"})
    [record] = [r for r in caplog.records if r.name == "weaver.access"]
    assert (record.method, record.route, record.status) == ("GET", "/contacts/{contact_id}", 404)
    assert "abc123" not in record.getMessage() and "s3cr3t" not in record.getMessage()


def test_json_lines_carry_the_request_id():
    record = logging.LogRecord("weaver.test", logging.INFO, __file__, 1, "hello %s", ("world",), None)
    record.job_id = "j1"
    token = request_id_var.set("req-1234567")
    try:
        RequestIdFilter().filter(record)
    finally:
        request_id_var.reset(token)
    line = json.loads(JsonFormatter().format(record))
    assert line["message"] == "hello world" and line["request_id"] == "req-1234567" and line["job_id"] == "j1" and line["level"] == "info"


def test_metrics_need_a_token_and_report_store_and_traffic(app, services):
    import_vcard(services, CARD)
    assert TestClient(app).get("/metrics").status_code == 401
    TestClient(app, headers=carddav_headers(app)).request("PROPFIND", "/carddav/", headers={"Depth": "0"})
    body = TestClient(app, headers=bearer_headers(app, ["read"])).get("/metrics")
    assert body.status_code == 200 and body.headers["content-type"].startswith("text/plain")
    text = body.text
    assert 'weaver_contacts{state="active"} 1.0' in text
    assert 'weaver_reviews_open' in text and 'weaver_sync_jobs{state="due"} 0.0' in text
    assert 'weaver_carddav_requests_total{method="PROPFIND",status="207"} 1.0' in text
    assert 'weaver_http_requests_total{method="PROPFIND",route="/carddav/{path:path}",status="207"} 1.0' in text
    assert "weaver_http_request_duration_seconds_bucket" in text


def test_env_example_placeholders_never_start_in_production():
    import pytest

    from app.core.config import ConfigurationError, Settings, validate_for_startup

    good = {"environment": "production", "admin_password": "a-strong-password-123", "secret_key": "s" * 40, "database_url": "postgresql+psycopg://weaver:real-password@db/weaver"}
    assert validate_for_startup(Settings(**good)) == []
    for field, value in (("admin_password", "change-me-to-a-long-password"), ("secret_key", "change-me-to-a-long-random-key"), ("database_url", "postgresql+psycopg://weaver:change-me@db/weaver")):
        with pytest.raises(ConfigurationError):
            validate_for_startup(Settings(**{**good, field: value}))
