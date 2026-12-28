"""Console sign-in through an OpenID Connect provider: Authentik, Authelia, Pocket ID, …

The authorization code flow with PKCE (S256), plus a nonce. The verifier, nonce and where to go
afterwards wait server-side in `oauth_flows` (single use, 15 minutes); the public callback is
authorized only by its `state`. The provider is found through its discovery document
(`{issuer}/.well-known/openid-configuration`).

The id_token comes straight from the provider's token endpoint over TLS, which OpenID Connect
accepts in place of checking its signature (OIDC Core 3.1.3.7). Its issuer, audience, expiry and
nonce are still checked. Only a subject or a verified email on `WEAVER_OIDC_ALLOWED` gets in, and it
becomes the single operator: a session exactly like a password login (cookie, CSRF token, auth
events). API tokens and CardDAV app passwords don't change.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import httpx

from app.core.config import Settings
from app.core.storage import ContactStore
from app.services.microsoft_auth import _id_token_claims

logger = logging.getLogger("weaver.oidc")

FLOW_TTL = timedelta(minutes=15)
DISCOVERY_TTL_SECONDS = 3600
CLOCK_SKEW_SECONDS = 120


class OIDCError(RuntimeError):
    """Sign-in failed. `reason` is a short code for the auth event; the message is for the person."""

    def __init__(self, message: str, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class OIDCIdentity:
    subject: str
    email: str | None
    name: str | None
    matched: str  # what the allowlist matched: "sub" or "email"


class OIDCService:
    def __init__(self, store: ContactStore, settings: Settings) -> None:
        self.store = store
        self.settings = settings
        self.transport: httpx.BaseTransport | None = None
        self._discovery: tuple[dict, float] | None = None
        self._lock = threading.Lock()

    @property
    def configured(self) -> bool:
        return self.settings.oidc_configured

    @property
    def allowed(self) -> set[str]:
        return {x.strip().casefold() for x in (self.settings.oidc_allowed or "").split(",") if x.strip()}

    @property
    def redirect_uri(self) -> str:
        return self.settings.weaver_base_url.rstrip("/") + "/auth/oidc/callback"

    # ------------------------------------------------------------------ the flow

    def start(self, *, next_path: str | None = None) -> str:
        """Where to send the browser: the provider's authorization endpoint."""
        config = self.discovery()
        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        self.store.save_oauth_flow(state, "oidc", verifier, {"nonce": nonce, "next": safe_next(next_path)}, datetime.now(UTC))
        query = {"client_id": self.settings.oidc_client_id, "response_type": "code", "redirect_uri": self.redirect_uri, "scope": self.settings.oidc_scopes, "state": state, "nonce": nonce, "code_challenge": challenge, "code_challenge_method": "S256"}
        return f"{config['authorization_endpoint']}?{urlencode(query)}"

    def complete(self, code: str, state: str) -> tuple[OIDCIdentity, str]:
        """Exchange the code and check who it is. Returns the identity and the path to go to."""
        flow = self.store.take_oauth_flow(state, "oidc", datetime.now(UTC) - FLOW_TTL)
        if flow is None:
            raise OIDCError("This sign-in link has expired or was already used. Start again.", "unknown_state")
        verifier, data = flow
        config = self.discovery()
        form = {"grant_type": "authorization_code", "code": code, "redirect_uri": self.redirect_uri, "code_verifier": verifier, "client_id": self.settings.oidc_client_id}
        auth = None
        if self.settings.oidc_client_secret:
            auth = (self.settings.oidc_client_id or "", self.settings.oidc_client_secret)  # client_secret_basic
        try:
            with httpx.Client(transport=self.transport, timeout=15) as client:
                response = client.post(config["token_endpoint"], data=form, auth=auth, headers={"Accept": "application/json"})
        except httpx.HTTPError as exc:
            raise OIDCError("Couldn't reach the sign-in provider. Try again.", "provider_unreachable") from exc
        if response.status_code != 200:
            logger.warning("oidc_token_error status=%s", response.status_code)
            raise OIDCError("The sign-in provider refused the sign-in. Start again.", "token_error")
        claims = _id_token_claims(response.json().get("id_token"))
        self._check_claims(claims, config, data.get("nonce"))
        return self._identity(claims), data.get("next") or "/console"

    def _check_claims(self, claims: dict, config: dict, nonce: str | None) -> None:
        if not claims:
            raise OIDCError("The sign-in provider sent no identity.", "no_id_token")
        audience = claims.get("aud")
        audiences = audience if isinstance(audience, list) else [audience]
        now = time.time()
        if claims.get("iss") != config["issuer"]:
            raise OIDCError("The sign-in came from an unexpected issuer.", "bad_issuer")
        if self.settings.oidc_client_id not in audiences or (len(audiences) > 1 and claims.get("azp") not in (None, self.settings.oidc_client_id)):
            raise OIDCError("The sign-in was meant for another application.", "bad_audience")
        if not isinstance(claims.get("exp"), (int, float)) or claims["exp"] + CLOCK_SKEW_SECONDS < now:
            raise OIDCError("The sign-in has expired. Start again.", "expired")
        if not nonce or not secrets.compare_digest(str(claims.get("nonce") or ""), nonce):
            raise OIDCError("The sign-in didn't match this browser. Start again.", "bad_nonce")
        if not claims.get("sub"):
            raise OIDCError("The sign-in provider sent no subject.", "no_subject")

    def _identity(self, claims: dict) -> OIDCIdentity:
        subject = str(claims["sub"])
        email = claims.get("email")
        verified = claims.get("email_verified")
        # Some providers send "true" as a string; a missing claim isn't proof of anything.
        email_ok = bool(email) and (verified is True or str(verified).lower() == "true")
        allowed = self.allowed
        if subject.casefold() in allowed:
            matched = "sub"
        elif email_ok and str(email).casefold() in allowed:
            matched = "email"
        else:
            raise OIDCError("That account isn't allowed to sign in to Weaver.", "not_allowed")
        return OIDCIdentity(subject=subject, email=email if email_ok else None, name=claims.get("name") or claims.get("preferred_username"), matched=matched)

    # ------------------------------------------------------------------ discovery

    def discovery(self) -> dict:
        if not self.configured:
            raise OIDCError("Single sign-on isn't configured.", "not_configured")
        with self._lock:
            if self._discovery and self._discovery[1] > time.monotonic():
                return self._discovery[0]
            issuer = (self.settings.oidc_issuer or "").rstrip("/")
            try:
                with httpx.Client(transport=self.transport, timeout=10) as client:
                    response = client.get(f"{issuer}/.well-known/openid-configuration", headers={"Accept": "application/json"})
                response.raise_for_status()
                config = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                logger.warning("oidc_discovery_failed issuer=%s", issuer)
                raise OIDCError("Couldn't reach the sign-in provider. Try again, or sign in with the password.", "provider_unreachable") from exc
            missing = [k for k in ("issuer", "authorization_endpoint", "token_endpoint") if not config.get(k)]
            if missing or config["issuer"].rstrip("/") != issuer:
                raise OIDCError("The sign-in provider's configuration doesn't match WEAVER_OIDC_ISSUER.", "bad_discovery")
            for key in ("authorization_endpoint", "token_endpoint"):
                if not config[key].startswith("https://") and not self.settings.is_development:
                    raise OIDCError("The sign-in provider must use https.", "bad_discovery")
            self._discovery = (config, time.monotonic() + DISCOVERY_TTL_SECONDS)
            return config


def safe_next(path: str | None) -> str:
    """Only a path on this site: never another host (`//evil`, `/\\evil`, `https://…`)."""
    if not path or not path.startswith("/") or path.startswith("//") or path.startswith("/\\"):
        return "/console"
    return path
