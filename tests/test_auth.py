from __future__ import annotations

import base64
import json
import re
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.core.config import ConfigurationError, Settings, validate_for_startup
from app.core.security import is_encrypted
from app.main import create_app
from app.schemas.contact import AccountConfig
from tests.helpers import api_client, bearer_headers, carddav_headers

# Routes that are deliberately reachable without credentials.
PUBLIC_ROUTES = {("GET", "/"), ("GET", "/health"), ("POST", "/auth/login"), ("GET", "/integrations/microsoft/callback"), ("GET", "/integrations/google/callback"), ("GET", "/console"), ("GET", "/console/{path:path}"), ("GET", "/feeds/{token}.ics"), ("GET", "/auth/methods"), ("GET", "/auth/oidc/start"), ("GET", "/auth/oidc/callback")}
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _flatten(routes):
    """FastAPI >= 0.16x wraps included routers in a lazy `_IncludedRouter`; older versions copy the
    APIRoutes onto the app. Walk both shapes so the sweep can't silently see nothing."""
    for route in routes:
        if isinstance(route, APIRoute):
            yield route
        elif hasattr(route, "original_router"):
            yield from _flatten(route.original_router.routes)


def _api_routes(app):
    seen = set()
    for route in _flatten(app.routes):
        for method in sorted(route.methods - {"HEAD"}):
            if (method, route.path) not in seen:
                seen.add((method, route.path))
                yield method, route.path


def _concrete(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "x", path)


def _login(client: TestClient, password: str = "test-admin-password") -> str:
    response = client.post("/auth/login", json={"username": "admin", "password": password})
    assert response.status_code == 200, response.text
    return response.json()["csrf_token"]


@pytest.fixture
def booted(app):
    app.state.services.auth.bootstrap_defaults()
    return app


# ---------------------------------------------------------------- every route is protected


def test_every_non_public_route_rejects_anonymous_requests(booted):
    client = TestClient(booted)
    checked = []
    for method, path in _api_routes(booted):
        if (method, path) in PUBLIC_ROUTES:
            continue
        response = client.request(method, _concrete(path), json={})
        assert response.status_code == 401, f"{method} {path} -> {response.status_code}"
        assert "www-authenticate" in response.headers
        checked.append(path)
    assert len(checked) >= 35  # guard against the sweep silently matching nothing


def test_scopes_are_enforced_per_router(booted):
    read_only = TestClient(booted, headers=bearer_headers(booted, ["read"]))
    routes = list(_api_routes(booted))
    assert len(routes) >= 35
    for method, path in routes:
        if (method, path) in PUBLIC_ROUTES:
            continue
        response = read_only.request(method, _concrete(path), json={})
        # The whole-Weaver export is admin-only despite its path: everything in one file.
        if path.startswith(("/admin", "/carddav", "/.well-known", "/integrations")) or path == "/export/weaver" or method in WRITE_METHODS and path != "/auth/logout":
            assert response.status_code == 403, f"{method} {path} -> {response.status_code}"
        else:
            assert response.status_code != 403, f"{method} {path} should be readable"


def test_api_docs_only_in_development(tmp_path):
    production = create_app(Settings(environment="production", database_url=f"sqlite+pysqlite:///{tmp_path / 'p.db'}", admin_password="a-strong-password-123", secret_key="s" * 40, auto_migrate=False))
    client = TestClient(production)
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404
    assert client.get("/health").json() == {"status": "ok"}


# ---------------------------------------------------------------- secrets never leak


def test_secrets_are_write_only_and_encrypted_at_rest(booted, store):
    client = api_client(booted)
    created = client.post("/admin/accounts", json={"tenant_id": "default", "provider": "microsoft", "username": "svc-graph", "auth_mode": "service", "secret_value": "graph-refresh-token-value"})
    assert created.status_code == 200
    assert "secret_value" not in created.json() and created.json()["has_secret"] is True

    stored = store.get_account_by_username("svc-graph")
    assert is_encrypted(stored.secret_value) and "graph-refresh-token-value" not in stored.secret_value
    assert booted.state.services.auth.reveal_secret(stored) == "graph-refresh-token-value"

    client.post("/admin/app-passwords", json={"label": "phone"})
    for path in ("/admin/accounts", "/admin/api-tokens", "/admin/app-passwords", "/admin/auth-events"):
        body = client.get(path).text
        assert "graph-refresh-token-value" not in body
        assert "secret_hash" not in body and "$argon2" not in body, path
        assert "test-admin-password" not in body


def test_operator_password_cannot_be_set_through_accounts_api(booted):
    response = api_client(booted).post("/admin/accounts", json={"tenant_id": "default", "provider": "weaver", "username": "eve", "auth_mode": "basic", "secret_value": "pw"})
    assert response.status_code == 400


def test_startup_encrypts_legacy_plaintext_secrets(app, store):
    store.upsert_account(AccountConfig(tenant_id="default", provider="apple", username="icloud", auth_mode="basic", secret_value="abcd-efgh-ijkl-mnop"))
    store.upsert_account(AccountConfig(account_id="default:admin", tenant_id="default", provider="weaver", username="admin", auth_mode="basic", secret_value="admin-secret"))  # pre-M1 bootstrap row
    app.state.services.auth.bootstrap_defaults()
    assert is_encrypted(store.get_account_by_username("icloud").secret_value)
    assert store.get_account_by_username("admin").secret_value is None


def test_env_secret_refs_resolve_without_storing_anything(booted, monkeypatch):
    monkeypatch.setenv("GRAPH_SECRET", "from-env")
    account = AccountConfig(tenant_id="default", provider="microsoft", username="svc", auth_mode="service", secret_ref="env:GRAPH_SECRET")
    assert booted.state.services.auth.reveal_secret(account) == "from-env"


# ---------------------------------------------------------------- console sessions


def test_login_sets_hardened_cookie_and_session_works(booted):
    client = TestClient(booted)
    response = client.post("/auth/login", json={"username": "admin", "password": "test-admin-password"})
    assert response.status_code == 200
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/" in cookie
    assert set(response.json()["scopes"]) == {"read", "write", "admin"}
    assert client.get("/contacts").status_code == 200
    assert client.get("/auth/session").json()["via"] == "session"


def test_session_mutations_require_csrf_token(booted):
    client = TestClient(booted)
    csrf = _login(client)
    payload = {"label": "agent", "scopes": ["read"]}
    assert client.post("/admin/api-tokens", json=payload).status_code == 403
    assert client.post("/admin/api-tokens", json=payload, headers={"X-CSRF-Token": "wrong"}).status_code == 403
    assert client.post("/admin/api-tokens", json=payload, headers={"X-CSRF-Token": csrf}).status_code == 201


def test_logout_ends_the_session(booted):
    client = TestClient(booted)
    csrf = _login(client)
    stolen_cookie = client.cookies.get("weaver_session")
    assert client.post("/auth/logout", headers={"X-CSRF-Token": csrf}).status_code == 200
    replay = TestClient(booted, cookies={"weaver_session": stolen_cookie})
    assert replay.get("/contacts").status_code == 401


def test_session_cookie_value_is_not_stored(booted, store):
    client = TestClient(booted)
    _login(client)
    raw = client.cookies.get("weaver_session")
    with store.engine.connect() as connection:
        dump = json.dumps([list(map(str, row)) for row in connection.exec_driver_sql("SELECT * FROM sessions")])
    assert raw not in dump


def test_operator_password_is_not_basic_auth(booted):
    basic = base64.b64encode(b"admin:test-admin-password").decode()
    for path in ("/contacts", "/admin/metrics", "/carddav/addressbooks"):
        assert TestClient(booted).get(path, headers={"Authorization": f"Basic {basic}"}).status_code in {401, 403}


# ---------------------------------------------------------------- lockout and audit


def test_repeated_failures_lock_out_even_the_right_password(booted, store):
    client = TestClient(booted)
    for _ in range(5):
        assert client.post("/auth/login", json={"username": "admin", "password": "nope"}).status_code == 401
    locked = client.post("/auth/login", json={"username": "admin", "password": "test-admin-password"})
    assert locked.status_code == 429 and "retry-after" in locked.headers
    kinds = [event.kind for event in store.list_auth_events(username="admin")]
    assert kinds.count("login_failure") == 5 and "lockout" in kinds


def test_unknown_usernames_count_towards_lockout(booted):
    client = TestClient(booted)
    for _ in range(5):
        assert client.post("/auth/login", json={"username": "ghost", "password": "x"}).status_code == 401
    assert client.post("/auth/login", json={"username": "ghost", "password": "x"}).status_code == 429


def test_carddav_failures_do_not_lock_the_console(booted):
    bad = base64.b64encode(b"admin:wrong-app-password").decode()
    client = TestClient(booted)
    for _ in range(6):
        client.get("/carddav/addressbooks", headers={"Authorization": f"Basic {bad}"})
    assert client.get("/carddav/addressbooks", headers={"Authorization": f"Basic {bad}"}).status_code == 429
    _login(client)  # the console channel is unaffected


def test_old_failures_outside_the_window_are_forgiven(booted, store):
    from app.schemas.auth import AuthEvent

    long_ago = datetime.now(UTC) - timedelta(hours=2)
    for _ in range(10):
        store.record_auth_event(AuthEvent(kind="login_failure", username="admin", occurred_at=long_ago))
    _login(TestClient(booted))


# ---------------------------------------------------------------- tokens and app passwords


def test_api_token_lifecycle(booted, store):
    admin = api_client(booted)
    issued = admin.post("/admin/api-tokens", json={"label": "annie", "scopes": ["read"]}).json()
    assert issued["secret"].startswith("wvr_pat_")
    token_client = TestClient(booted, headers={"Authorization": f"Bearer {issued['secret']}"})
    assert token_client.get("/contacts").status_code == 200
    assert store.get_credential(issued["credential_id"]).last_used_at is not None
    listed = admin.get("/admin/api-tokens").json()
    assert issued["secret"] not in json.dumps(listed)

    assert admin.delete(f"/admin/api-tokens/{issued['credential_id']}").status_code == 200
    assert token_client.get("/contacts").status_code == 401
    assert any(e.kind == "credential_revoked" for e in store.list_auth_events())


def test_tampered_and_expired_tokens_are_rejected(booted, store):
    headers = bearer_headers(booted, ["read"])
    token = headers["Authorization"].removeprefix("Bearer ")
    assert TestClient(booted, headers={"Authorization": f"Bearer {token[:-2]}zz"}).get("/contacts").status_code == 401
    assert TestClient(booted, headers={"Authorization": "Bearer not-a-weaver-token"}).get("/contacts").status_code == 401

    credential_id = token.split("_")[2]
    credential = store.get_credential(credential_id)
    credential.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    store.upsert_credential(credential)
    assert TestClient(booted, headers=headers).get("/contacts").status_code == 401


def test_app_password_lifecycle(booted):
    admin = api_client(booted)
    issued = admin.post("/admin/app-passwords", json={"label": "Ethan's iPhone"}).json()
    assert re.fullmatch(r"[a-z2-9]{4}(-[a-z2-9]{4}){4}", issued["secret"])
    headers = {"Authorization": "Basic " + base64.b64encode(f"{issued['username']}:{issued['secret']}".encode()).decode()}
    device = TestClient(booted, headers=headers)
    assert device.options("/carddav/").status_code == 200
    assert device.get("/contacts").status_code == 403  # an app password only opens CardDAV
    admin.delete(f"/admin/app-passwords/{issued['credential_id']}")
    assert device.options("/carddav/").status_code == 401


def test_review_actor_comes_from_the_authenticated_principal(booted, store):
    from app.schemas.contact import ReviewQueueItem

    review = store.upsert_review(ReviewQueueItem(review_type="merge", reason="r"))
    resolved = api_client(booted).post(f"/admin/reviews/{review.review_id}/resolve", json={"state": "resolved", "actor": "someone-else"})
    assert resolved.json()["actor"] == "admin"


def test_carddav_headers_helper_issues_working_credentials(booted):
    assert TestClient(booted).options("/carddav/", headers=carddav_headers(booted)).status_code == 200


# ---------------------------------------------------------------- bootstrap and configuration


def test_operator_password_is_hashed_and_env_is_authoritative(settings, services, store):
    from dataclasses import replace

    from app.core.container import build_services

    services.auth.bootstrap_defaults()
    [credential] = [c for c in store.list_credentials(kind="password") if c.revoked_at is None]
    assert credential.secret_hash.startswith("$argon2id$")
    assert store.get_account_by_username("admin").secret_value is None

    app = create_app(settings, services)
    client = TestClient(app)
    _login(client)
    services.auth.bootstrap_defaults()  # unchanged password: no rotation, session survives
    assert client.get("/contacts").status_code == 200

    rotated = build_services(replace(settings, admin_password="a-brand-new-password"), store)
    rotated.auth.bootstrap_defaults()
    assert client.get("/contacts").status_code == 401  # rotation ends existing sessions
    assert TestClient(app).post("/auth/login", json={"username": "admin", "password": "test-admin-password"}).status_code == 401
    assert TestClient(app).post("/auth/login", json={"username": "admin", "password": "a-brand-new-password"}).status_code == 200


@pytest.mark.parametrize(
    ("password", "secret_key", "message"),
    [
        (None, "k" * 40, "WEAVER_ADMIN_PASSWORD is unset"),
        ("admin-secret", "k" * 40, "well-known default"),
        ("short", "k" * 40, "at least 12"),
        ("a-strong-password-123", None, "WEAVER_SECRET_KEY must be set"),
        ("a-strong-password-123", "too-short", "WEAVER_SECRET_KEY must be set"),
    ],
)
def test_production_refuses_unsafe_configuration(password, secret_key, message):
    with pytest.raises(ConfigurationError, match=message):
        validate_for_startup(Settings(environment="production", admin_password=password, secret_key=secret_key))
    with pytest.raises(ConfigurationError):
        create_app(Settings(environment="production", admin_password=password, secret_key=secret_key))


def test_development_allows_defaults_with_a_warning():
    assert validate_for_startup(Settings(environment="local")) != []
    assert validate_for_startup(Settings(environment="production", admin_password="a-strong-password-123", secret_key="k" * 40)) == []
