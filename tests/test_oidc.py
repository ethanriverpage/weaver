"""Console sign-in through an OIDC provider (authorization code + PKCE)."""

from __future__ import annotations

import base64
import hashlib
import json
import time
from dataclasses import replace
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

ISSUER = "https://id.example.test/application/o/weaver"


def _b64(data: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()


class FakeProvider:
    """Discovery and a token endpoint. `claims` shape the next id_token."""

    def __init__(self) -> None:
        self.claims: dict = {}
        self.pending: dict[str, dict] = {}  # code -> the authorize request
        self.token_requests: list[dict] = []
        self.issuer = ISSUER

    def authorize(self, url: str, claims: dict | None = None) -> str:
        query = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        code = f"code-{len(self.pending)}"
        self.pending[code] = query
        self.claims = claims or {}
        return code

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/.well-known/openid-configuration"):
            return httpx.Response(200, json={"issuer": self.issuer, "authorization_endpoint": "https://id.example.test/authorize", "token_endpoint": "https://id.example.test/token", "jwks_uri": "https://id.example.test/jwks"})
        if request.url.path == "/token":
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            self.token_requests.append({**form, "authorization": request.headers.get("authorization")})
            asked = self.pending.pop(form.get("code"), None)
            challenge = base64.urlsafe_b64encode(hashlib.sha256(form.get("code_verifier", "").encode()).digest()).rstrip(b"=").decode()
            if asked is None or asked["code_challenge"] != challenge or form.get("redirect_uri") != asked["redirect_uri"]:
                return httpx.Response(400, json={"error": "invalid_grant"})
            claims = {"iss": ISSUER, "aud": "weaver", "sub": "u-123", "exp": time.time() + 300, "iat": time.time(), "nonce": asked["nonce"], "email": "ethan@home.example", "email_verified": True, "name": "Ethan"} | self.claims
            claims = {k: v for k, v in claims.items() if v is not None}
            return httpx.Response(200, json={"access_token": "at", "token_type": "Bearer", "id_token": f"{_b64({'alg': 'RS256'})}.{_b64(claims)}.sig"})
        return httpx.Response(404)


@pytest.fixture
def sso(settings, store):
    from app.core.container import build_services
    from app.main import create_app

    def make(**overrides):
        configured = replace(settings, **({"oidc_issuer": ISSUER, "oidc_client_id": "weaver", "oidc_client_secret": "s3cret", "oidc_allowed": "ethan@home.example"} | overrides))
        services = build_services(configured, store)
        services.auth.bootstrap_defaults()  # what the lifespan does
        provider = FakeProvider()
        services.oidc.transport = httpx.MockTransport(provider.handler)
        return TestClient(create_app(configured, services), follow_redirects=False), services, provider

    return make


def sign_in(client: TestClient, provider: FakeProvider, claims: dict | None = None, next_path: str | None = None) -> httpx.Response:
    start = client.get("/auth/oidc/start", params={"next": next_path} if next_path else None)
    assert start.status_code == 303, start.text
    location = start.headers["location"]
    query = parse_qs(urlparse(location).query)
    assert location.startswith("https://id.example.test/authorize?") and query["code_challenge_method"] == ["S256"] and query["scope"] == ["openid email profile"]
    code = provider.authorize(location, claims)
    return client.get("/auth/oidc/callback", params={"code": code, "state": query["state"][0]})


def test_an_allowlisted_identity_signs_in_as_the_operator(sso):
    client, services, provider = sso()
    assert client.get("/auth/methods").json() == {"password": True, "sso": "single sign-on"}
    done = sign_in(client, provider, next_path="/console/contacts")
    assert done.status_code == 200 and 'url=/console/contacts"' in done.text
    cookie = done.headers["set-cookie"]
    assert "weaver_session=" in cookie and "HttpOnly" in cookie and "samesite=strict" in cookie.lower()
    session = client.get("/auth/session").json()
    assert session["username"] == services.settings.admin_username and "admin" in session["scopes"] and session["csrf_token"]
    # Writes still need the CSRF token, as after a password login.
    assert client.post("/contacts", json={"display_name": "X"}).status_code == 403
    assert provider.token_requests[0]["authorization"].startswith("Basic ")  # client_secret_basic
    event = services.store.list_auth_events(kind="login_success")[0]
    assert event.detail == {"method": "oidc", "subject": "u-123", "email": "ethan@home.example", "matched": "email"}


def test_the_subject_can_be_allowlisted_and_a_public_client_works(sso):
    client, _, provider = sso(oidc_allowed="u-123", oidc_client_secret=None)
    assert sign_in(client, provider, claims={"email": None, "email_verified": None}).status_code == 200
    assert provider.token_requests[0]["authorization"] is None and provider.token_requests[0]["client_id"] == "weaver"


@pytest.mark.parametrize(
    ("claims", "reason"),
    [
        ({"email": "someone@else.example"}, "not_allowed"),
        ({"email_verified": False}, "not_allowed"),  # an unverified email never matches
        ({"iss": "https://evil.example"}, "bad_issuer"),
        ({"aud": "another-app"}, "bad_audience"),
        ({"exp": time.time() - 3600}, "expired"),
        ({"nonce": "replayed"}, "bad_nonce"),
    ],
)
def test_bad_identities_are_refused_and_logged(sso, claims, reason):
    client, services, provider = sso()
    refused = sign_in(client, provider, claims=claims)
    assert refused.status_code in (400, 403) and "set-cookie" not in refused.headers
    assert client.get("/auth/session").status_code == 401
    assert services.store.list_auth_events(kind="login_failure")[0].detail == {"method": "oidc", "reason": reason}


def test_a_state_works_once_and_next_stays_on_this_site(sso):
    client, _, provider = sso()
    start = client.get("/auth/oidc/start", params={"next": "//evil.example/x"})
    location = start.headers["location"]
    state = parse_qs(urlparse(location).query)["state"][0]
    code = provider.authorize(location)
    first = client.get("/auth/oidc/callback", params={"code": code, "state": state})
    assert first.status_code == 200 and 'url=/console"' in first.text  # not the other host
    again = client.get("/auth/oidc/callback", params={"code": code, "state": state})
    assert again.status_code == 400 and "expired or was already used" in again.text
    assert client.get("/auth/oidc/callback", params={"error": "access_denied"}).status_code == 400


def test_password_login_can_be_turned_off_but_only_once_sso_works(sso, settings, store):
    from app.core.container import build_services
    from app.main import create_app

    client, _, _ = sso(password_login=False)
    assert client.get("/auth/methods").json() == {"password": False, "sso": "single sign-on"}
    assert client.post("/auth/login", json={"username": settings.admin_username, "password": settings.effective_admin_password()}).status_code == 403
    # Without SSO configured, "off" is ignored: no way to lock the operator out.
    plain = replace(settings, password_login=False)
    lone_services = build_services(plain, store)
    lone_services.auth.bootstrap_defaults()
    lone = TestClient(create_app(plain, lone_services))
    assert lone.get("/auth/methods").json() == {"password": True, "sso": None}
    assert lone.post("/auth/login", json={"username": settings.admin_username, "password": settings.effective_admin_password()}).status_code == 200
    assert lone.get("/auth/oidc/start").status_code == 503


def test_an_unreachable_or_mismatched_provider(sso):
    client, services, provider = sso()
    provider.issuer = "https://id.example.test/other"
    assert client.get("/auth/oidc/start").status_code == 503
    services.oidc.transport = httpx.MockTransport(lambda request: httpx.Response(500))
    assert client.get("/auth/oidc/start").status_code == 503
