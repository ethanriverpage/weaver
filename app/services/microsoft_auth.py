"""Microsoft sign-in for Graph sync: OAuth 2.0 auth-code + PKCE against the Microsoft
identity platform (v2.0), one Weaver account per mailbox (delegated permissions).

This is plain OAuth over httpx rather than MSAL: Weaver only needs the authorize URL, two token
requests and the id_token claims, MSAL's own HTTP stack and token cache would sit beside the
encrypted account store, and httpx keeps every Microsoft call mockable in one way (respx).

- `start()` keeps the PKCE verifier server-side (`oauth_flows`, single use, 15 minutes) and
  returns the authorize URL.
- `complete()` runs on the public callback: the `state` it was given is the only thing that
  authorizes it, since Microsoft redirects back cross-site and the SameSite=Strict session cookie
  is not sent. It stores the refresh token encrypted on the account.
- `access_token()` refreshes on demand, stores the rotated refresh token, and marks the account
  `needs_reconnect` when Microsoft refuses it (revoked consent, expired, password reset).
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import secrets
import threading
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import httpx

from app.core.config import Settings
from app.core.storage import ContactStore
from app.schemas.contact import AccountConfig

logger = logging.getLogger("weaver.microsoft")

LOGIN = "https://login.microsoftonline.com"
SCOPES = ("openid", "profile", "offline_access", "User.Read", "Contacts.ReadWrite")
# Asked for only when connecting with `calendar=true`: an account connected without it keeps
# refreshing with the scopes it consented to, so adding calendars never breaks contact sync.
CALENDAR_SCOPE = "Calendars.Read"


def account_scopes(account: AccountConfig) -> tuple[str, ...]:
    """The scopes this account consented to (older accounts: the contact scopes)."""
    return tuple(account.scopes) if account.scopes else SCOPES


def has_calendar(account: AccountConfig) -> bool:
    return CALENDAR_SCOPE in account_scopes(account)
FLOW_TTL = timedelta(minutes=15)


class MicrosoftAuthError(RuntimeError):
    """Sign-in or token refresh failed; `reconnect` means the operator must sign in again."""

    def __init__(self, message: str, *, reconnect: bool = False) -> None:
        super().__init__(message)
        self.reconnect = reconnect


class MicrosoftAuthService:
    def __init__(self, store: ContactStore, settings: Settings, protect, reveal) -> None:
        self.store = store
        self.settings = settings
        self._protect = protect  # AuthService.protect_account
        self._reveal = reveal  # AuthService.reveal_secret
        self.transport: httpx.BaseTransport | None = None  # tests swap in a mock
        self._tokens: dict[str, tuple[str, datetime]] = {}
        self._lock = threading.Lock()

    @property
    def configured(self) -> bool:
        return bool(self.settings.microsoft_client_id)

    def _require_configured(self) -> str:
        if not self.settings.microsoft_client_id:
            raise MicrosoftAuthError("Microsoft sign-in isn't configured: set WEAVER_MS_CLIENT_ID (and WEAVER_MS_CLIENT_SECRET); see docs/Microsoft-Sync.md")
        return self.settings.microsoft_client_id

    # ------------------------------------------------------------------ sign-in

    def start(self, *, tenant: str | None = None, actor: str | None = None, calendar: bool = False) -> str:
        client_id = self._require_configured()
        tenant = tenant or self.settings.microsoft_tenant
        scopes = (*SCOPES, CALENDAR_SCOPE) if calendar else SCOPES
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        self.store.save_oauth_flow(state, "microsoft", verifier, {"tenant": tenant, "actor": actor, "scopes": list(scopes)}, datetime.now(UTC))
        query = {
            "client_id": client_id,
            "response_type": "code",
            "redirect_uri": self.settings.microsoft_redirect_uri,
            "response_mode": "query",
            "scope": " ".join(scopes),
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "prompt": "select_account",
        }
        return f"{LOGIN}/{tenant}/oauth2/v2.0/authorize?{urlencode(query)}"

    def complete(self, code: str, state: str) -> AccountConfig:
        client_id = self._require_configured()
        flow = self.store.take_oauth_flow(state, "microsoft", datetime.now(UTC) - FLOW_TTL)
        if flow is None:
            raise MicrosoftAuthError("This sign-in link has expired or was already used; start again from Weaver")
        verifier, data = flow
        tenant = data.get("tenant") or self.settings.microsoft_tenant
        scopes = tuple(data.get("scopes") or SCOPES)
        tokens = self._token_request(tenant, {"grant_type": "authorization_code", "client_id": client_id, "code": code, "redirect_uri": self.settings.microsoft_redirect_uri, "code_verifier": verifier, "scope": " ".join(scopes)})
        if not tokens.get("refresh_token"):
            raise MicrosoftAuthError("Microsoft returned no refresh token (is offline_access allowed for the app?)")
        claims = _id_token_claims(tokens.get("id_token"))
        user_id, ms_tenant = claims.get("oid"), claims.get("tid")
        username = claims.get("preferred_username") or claims.get("email") or user_id or "microsoft-account"
        account = next((a for a in self.store.list_accounts() if a.provider == "microsoft" and a.metadata.get("ms_user_id") == user_id and a.metadata.get("ms_tenant_id") == ms_tenant), None)
        now = datetime.now(UTC)
        if account is None:
            account = AccountConfig(tenant_id=self.settings.weaver_tenant_slug, provider="microsoft", username=username, auth_mode="token", scopes=list(SCOPES))
        account.username = username
        account.scopes = list(scopes)
        account.secret_value = tokens["refresh_token"]
        account.secret_ref = None
        account.metadata = {**account.metadata, "ms_user_id": user_id, "ms_tenant_id": ms_tenant, "authority": tenant, "display_name": claims.get("name"), "connected_at": now.isoformat(), "connected_by": data.get("actor"), "needs_reconnect": False}
        account.updated_at = now
        stored = self.store.upsert_account(self._protect(account))
        self._remember(stored.account_id, tokens)
        logger.info("microsoft_connected account_id=%s tenant=%s", stored.account_id, ms_tenant)
        return stored

    def disconnect(self, account: AccountConfig) -> AccountConfig:
        """Forget the refresh token. (Microsoft has no per-token revocation; to revoke everywhere,
        remove the app's consent in the account's or tenant's Microsoft settings.)"""
        account.secret_value = None
        account.secret_ref = None
        account.metadata = {**account.metadata, "needs_reconnect": True, "disconnected_at": datetime.now(UTC).isoformat()}
        account.updated_at = datetime.now(UTC)
        self._tokens.pop(account.account_id, None)
        return self.store.upsert_account(account)

    # ------------------------------------------------------------------ tokens

    def access_token(self, account: AccountConfig, *, force: bool = False) -> str:
        with self._lock:
            cached = self._tokens.get(account.account_id)
            if cached and not force and cached[1] > datetime.now(UTC) + timedelta(minutes=2):
                return cached[0]
            client_id = self._require_configured()
            account = self.store.get_account(account.account_id) or account  # another worker may have rotated it
            refresh = self._reveal(account)
            if not refresh:
                raise MicrosoftAuthError(f"Microsoft account {account.username} isn't connected; sign in again from /integrations/microsoft/connect", reconnect=True)
            try:
                tokens = self._token_request(account.metadata.get("authority") or self.settings.microsoft_tenant, {"grant_type": "refresh_token", "client_id": client_id, "refresh_token": refresh, "scope": " ".join(account_scopes(account))})
            except MicrosoftAuthError as exc:
                if exc.reconnect:
                    account.metadata = {**account.metadata, "needs_reconnect": True, "last_auth_error": str(exc)}
                    self.store.upsert_account(account)
                raise
            if tokens.get("refresh_token") and tokens["refresh_token"] != refresh:  # rotation
                account.secret_value = tokens["refresh_token"]
                account.metadata = {**account.metadata, "needs_reconnect": False}
                account.updated_at = datetime.now(UTC)
                self.store.upsert_account(self._protect(account))
            return self._remember(account.account_id, tokens)

    def _remember(self, account_id: str, tokens: dict) -> str:
        expires = datetime.now(UTC) + timedelta(seconds=int(tokens.get("expires_in") or 3600))
        self._tokens[account_id] = (tokens["access_token"], expires)
        return tokens["access_token"]

    def _token_request(self, tenant: str, form: dict) -> dict:
        if self.settings.microsoft_client_secret:
            form = {**form, "client_secret": self.settings.microsoft_client_secret}
        with httpx.Client(transport=self.transport, timeout=30) as client:
            response = client.post(f"{LOGIN}/{tenant}/oauth2/v2.0/token", data=form)
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.status_code == 200 and body.get("access_token"):
            return body
        error = body.get("error") or f"HTTP {response.status_code}"
        description = (body.get("error_description") or "").split("\r\n")[0]
        # invalid_grant: the refresh token is expired, revoked, or consent was withdrawn.
        raise MicrosoftAuthError(f"Microsoft sign-in failed: {error}: {description}".rstrip(": "), reconnect=error in ("invalid_grant", "interaction_required", "consent_required"))


def _id_token_claims(id_token: str | None) -> dict:
    """The id_token's claims. It came straight from Microsoft's token endpoint over TLS, which
    OpenID Connect accepts in place of checking the signature (OIDC Core 3.1.3.7)."""
    if not id_token or id_token.count(".") != 2:
        return {}
    payload = id_token.split(".")[1]
    try:
        return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except ValueError:
        return {}
