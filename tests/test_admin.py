from __future__ import annotations

from fastapi.testclient import TestClient

from tests.helpers import api_client


def test_health_metrics_and_config_admin_endpoints(app):
    with api_client(app) as client:
        tenant = client.post("/admin/tenants", json={"tenant_id": "pagetek", "name": "PageTek", "integrations": {"microsoft": {"tenant": "abc"}}})
        assert tenant.status_code == 200
        account = client.post("/admin/accounts", json={"tenant_id": "pagetek", "provider": "microsoft", "username": "svc-m365", "auth_mode": "service", "secret_ref": "env:M365_SECRET", "scopes": ["sync"]})
        assert account.status_code == 200
        metrics = client.get("/admin/metrics")
        health = client.get("/health")
        assert metrics.status_code == 200
        assert health.status_code == 200
        assert metrics.json()["sync_jobs"] >= 0
        assert client.get("/admin/tenants").json()[0]["tenant_id"] == "default"
        usernames = [item["username"] for item in client.get("/admin/accounts").json()]
        assert "svc-m365" in usernames


def test_app_factory_migrates_and_bootstraps_a_fresh_database(tmp_path):
    from app.core.config import Settings
    from app.main import create_app

    url = f"sqlite+pysqlite:///{tmp_path / 'nested' / 'fresh.db'}"
    app = create_app(Settings(environment="test", database_url=url, auto_migrate=True, admin_password="pw", secret_key="k" * 40))
    with TestClient(app) as client:  # the lifespan migrates the empty database, then bootstraps the operator
        assert client.get("/health").json() == {"status": "ok"}
        login = client.post("/auth/login", json={"username": "admin", "password": "pw"})
        assert login.status_code == 200
        accounts = client.get("/admin/accounts")
        assert accounts.status_code == 200
        assert [a["username"] for a in accounts.json()] == ["admin"]


def test_importing_app_main_has_no_side_effects():
    import importlib

    import app.main as main

    importlib.reload(main)
    assert not hasattr(main, "app")


def test_sign_in_setup_says_what_is_missing_without_secrets(app, services):
    client = api_client(app)
    before = {s["provider"]: s for s in client.get("/admin/integrations").json()}
    assert before["google"]["configured"] is False and before["google"]["settings"] == ["WEAVER_GOOGLE_CLIENT_ID", "WEAVER_GOOGLE_CLIENT_SECRET"]
    services.settings.google_client_id, services.settings.google_client_secret = "id", "hush"
    response = client.get("/admin/integrations")
    assert {s["provider"]: s["configured"] for s in response.json()}["google"] is True and "hush" not in response.text
