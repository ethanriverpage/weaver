"""Google sign-in for People API sync: OAuth 2.0 auth code + PKCE, one Weaver account per
Google account, using an OAuth client from a Google Cloud project you own.

Like Microsoft's (app/services/microsoft_auth.py): the PKCE verifier stays server-side
(`oauth_flows`, single use, 15 minutes), the public callback is authorized only by its `state`, and
the refresh token is stored encrypted on the account. `access_type=offline` + `prompt=consent`
make Google return a refresh token on every connect.

**Publish the OAuth app "In production"** in the Cloud console: while it is in "Testing", Google
expires refresh tokens after 7 days. An unverified app used only by its owner just shows a warning
screen at sign-in.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import secrets
import threading
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import httpx

from app.core.config import Settings
from app.core.storage import ContactStore
from app.schemas.contact import AccountConfig
from app.services.microsoft_auth import _id_token_claims

logger = logging.getLogger("weaver.google")

AUTHORIZE = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
REVOKE = "https://oauth2.googleapis.com/revoke"
SCOPES = ("openid", "email", "profile", "https://www.googleapis.com/auth/contacts")
FLOW_TTL = timedelta(minutes=15)


class GoogleAuthError(RuntimeError):
    def __init__(self, message: str, *, reconnect: bool = False) -> None:
        super().__init__(message)
        self.reconnect = reconnect


class GoogleAuthService:
    def __init__(self, store: ContactStore, settings: Settings, protect, reveal) -> None:
        self.store = store
        self.settings = settings
        self._protect = protect
        self._reveal = reveal
        self.transport: httpx.BaseTransport | None = None
        self._tokens: dict[str, tuple[str, datetime]] = {}
        self._lock = threading.Lock()

    @property
    def configured(self) -> bool:
        return bool(self.settings.google_client_id and self.settings.google_client_secret)

    def _client(self) -> tuple[str, str]:
        if not self.configured:
            raise GoogleAuthError("Google sign-in isn't configured: set WEAVER_GOOGLE_CLIENT_ID and WEAVER_GOOGLE_CLIENT_SECRET; see docs/Google-Sync.md")
        return self.settings.google_client_id, self.settings.google_client_secret  # type: ignore[return-value]

    def start(self, *, actor: str | None = None) -> str:
        client_id, _ = self._client()
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        self.store.save_oauth_flow(state, "google", verifier, {"actor": actor}, datetime.now(UTC))
        query = {"client_id": client_id, "response_type": "code", "redirect_uri": self.settings.google_redirect_uri, "scope": " ".join(SCOPES), "state": state, "code_challenge": challenge, "code_challenge_method": "S256", "access_type": "offline", "prompt": "consent select_account", "include_granted_scopes": "true"}
        return f"{AUTHORIZE}?{urlencode(query)}"

    def complete(self, code: str, state: str) -> AccountConfig:
        client_id, client_secret = self._client()
        flow = self.store.take_oauth_flow(state, "google", datetime.now(UTC) - FLOW_TTL)
        if flow is None:
            raise GoogleAuthError("This sign-in link has expired or was already used; start again from Weaver")
        verifier, data = flow
        tokens = self._token_request({"grant_type": "authorization_code", "client_id": client_id, "client_secret": client_secret, "code": code, "redirect_uri": self.settings.google_redirect_uri, "code_verifier": verifier})
        if not tokens.get("refresh_token"):
            raise GoogleAuthError("Google returned no refresh token; remove Weaver's access at myaccount.google.com/permissions and connect again")
        granted = set((tokens.get("scope") or "").split())
        if "https://www.googleapis.com/auth/contacts" not in granted:
            raise GoogleAuthError("Weaver needs access to your contacts; tick the contacts box on Google's consent screen")
        claims = _id_token_claims(tokens.get("id_token"))
        user_id, email = claims.get("sub"), claims.get("email")
        account = next((a for a in self.store.list_accounts() if a.provider == "google" and a.metadata.get("google_user_id") == user_id), None)
        now = datetime.now(UTC)
        if account is None:
            account = AccountConfig(tenant_id=self.settings.weaver_tenant_slug, provider="google", username=email or user_id or "google-account", auth_mode="token", scopes=list(SCOPES))
        account.username = email or account.username
        account.secret_value = tokens["refresh_token"]
        account.secret_ref = None
        account.metadata = {**account.metadata, "google_user_id": user_id, "display_name": claims.get("name"), "connected_at": now.isoformat(), "connected_by": data.get("actor"), "needs_reconnect": False}
        account.updated_at = now
        stored = self.store.upsert_account(self._protect(account))
        self._remember(stored.account_id, tokens)
        logger.info("google_connected account_id=%s", stored.account_id)
        return stored

    def disconnect(self, account: AccountConfig) -> AccountConfig:
        """Revoke the refresh token at Google (best effort) and forget it."""
        refresh = self._reveal(account)
        if refresh:
            try:
                with httpx.Client(transport=self.transport, timeout=15) as client:
                    client.post(REVOKE, data={"token": refresh})
            except httpx.HTTPError:
                logger.warning("google_revoke_failed account_id=%s", account.account_id)
        account.secret_value = None
        account.secret_ref = None
        account.metadata = {**account.metadata, "needs_reconnect": True, "disconnected_at": datetime.now(UTC).isoformat()}
        account.updated_at = datetime.now(UTC)
        self._tokens.pop(account.account_id, None)
        return self.store.upsert_account(account)

    def access_token(self, account: AccountConfig, *, force: bool = False) -> str:
        with self._lock:
            cached = self._tokens.get(account.account_id)
            if cached and not force and cached[1] > datetime.now(UTC) + timedelta(minutes=2):
                return cached[0]
            client_id, client_secret = self._client()
            account = self.store.get_account(account.account_id) or account
            refresh = self._reveal(account)
            if not refresh:
                raise GoogleAuthError(f"Google account {account.username} isn't connected; connect it again from Integrations", reconnect=True)
            try:
                tokens = self._token_request({"grant_type": "refresh_token", "client_id": client_id, "client_secret": client_secret, "refresh_token": refresh})
            except GoogleAuthError as exc:
                if exc.reconnect:
                    account.metadata = {**account.metadata, "needs_reconnect": True, "last_auth_error": str(exc)}
                    self.store.upsert_account(account)
                raise
            if tokens.get("refresh_token") and tokens["refresh_token"] != refresh:
                account.secret_value = tokens["refresh_token"]
                self.store.upsert_account(self._protect(account))
            return self._remember(account.account_id, tokens)

    def _remember(self, account_id: str, tokens: dict) -> str:
        self._tokens[account_id] = (tokens["access_token"], datetime.now(UTC) + timedelta(seconds=int(tokens.get("expires_in") or 3600)))
        return tokens["access_token"]

    def _token_request(self, form: dict) -> dict:
        with httpx.Client(transport=self.transport, timeout=30) as client:
            response = client.post(TOKEN, data=form)
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.status_code == 200 and body.get("access_token"):
            return body
        error = body.get("error") or f"HTTP {response.status_code}"
        # invalid_grant: revoked, expired (an app left in "Testing" expires them after 7 days), or password changed.
        raise GoogleAuthError(f"Google sign-in failed: {error}: {body.get('error_description') or ''}".rstrip(": "), reconnect=error == "invalid_grant")
