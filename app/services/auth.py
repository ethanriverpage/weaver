"""Authentication, credentials and secret protection.

Three ways in, each with its own credential type:

| Caller          | Credential                     | Transport                              | Scopes                |
|-----------------|--------------------------------|----------------------------------------|-----------------------|
| Console (human) | operator password -> session   | `weaver_session` cookie + X-CSRF-Token | read, write, admin    |
| Agents/scripts  | API token `wvr_pat_…`          | `Authorization: Bearer`                | chosen at issue time  |
| CardDAV devices | per-device app password        | `Authorization: Basic user:app-pass`   | carddav               |

The operator password only works on `POST /auth/login`, never as Basic auth on API routes.
"""

from __future__ import annotations

import base64
import binascii
import logging
import os
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, Request, status

from app.core.change_context import identify
from app.core.config import DEV_SECRET_KEY_PATH, Settings
from app.core.security import (
    SecretBox,
    digest,
    digest_matches,
    hash_password,
    is_encrypted,
    load_or_create_dev_secret_key,
    new_api_token,
    new_app_password,
    new_csrf_token,
    new_feed_token,
    new_session_id,
    parse_api_token,
    parse_feed_token,
    password_needs_rehash,
    verify_password,
)
from app.core.storage import ContactStore
from app.schemas.auth import ALL_OPERATOR_SCOPES, AuthEvent, Credential, IssuedCredential, Session
from app.schemas.contact import AccountConfig, TenantConfig

logger = logging.getLogger("weaver.auth")

SESSION_COOKIE = "weaver_session"
CSRF_HEADER = "x-csrf-token"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_TOUCH_INTERVAL = timedelta(minutes=1)
# A real argon2id hash to verify against when the username doesn't exist, so the response time
# doesn't reveal which usernames are valid.
_DUMMY_PASSWORD_HASH = hash_password(secrets.token_urlsafe(16))


@dataclass(slots=True)
class Principal:
    account_id: str
    username: str
    scopes: frozenset[str]
    via: str  # "session" | "api_token" | "app_password"
    credential_id: str | None = None
    session: Session | None = field(default=None, repr=False)


class AuthError(HTTPException):
    pass


class AuthService:
    def __init__(self, store: ContactStore, settings: Settings) -> None:
        self.store = store
        self.settings = settings
        self._secret_box: SecretBox | None = None

    # ------------------------------------------------------------------ bootstrap

    @property
    def operator_account_id(self) -> str:
        return f"{self.settings.weaver_tenant_slug}:admin"

    def bootstrap_defaults(self) -> None:
        """Idempotent startup work: default tenant, operator account and password hash, and
        encryption of any integration secret still stored in plaintext."""
        settings = self.settings
        existing_tenant = next((t for t in self.store.list_tenants() if t.tenant_id == settings.weaver_tenant_slug), None)
        if existing_tenant is None:
            self.store.upsert_tenant(TenantConfig(tenant_id=settings.weaver_tenant_slug, name="Default Weaver Tenant", integrations={"weaver": {"base_url": settings.weaver_base_url}}))

        existing = self.store.get_account(self.operator_account_id)
        now = datetime.now(UTC)
        self.store.upsert_account(
            AccountConfig(
                tenant_id=settings.weaver_tenant_slug,
                provider="weaver",
                account_id=self.operator_account_id,
                username=settings.admin_username,
                auth_mode="basic",
                secret_ref="env:WEAVER_ADMIN_PASSWORD",
                secret_value=None,
                scopes=list(ALL_OPERATOR_SCOPES),
                metadata={"bootstrap": True},
                created_at=existing.created_at if existing else now,
                updated_at=now,
            )
        )
        self._sync_operator_password(settings.effective_admin_password())
        self.encrypt_plaintext_integration_secrets()

    def _sync_operator_password(self, password: str) -> None:
        """WEAVER_ADMIN_PASSWORD is authoritative. Re-hash only when it changed (or the hash is outdated)."""
        current = [c for c in self.store.list_credentials(account_id=self.operator_account_id, kind="password") if c.revoked_at is None]
        if len(current) == 1 and verify_password(current[0].secret_hash, password) and not password_needs_rehash(current[0].secret_hash):
            return
        now = datetime.now(UTC)
        for credential in current:
            credential.revoked_at = now
            self.store.upsert_credential(credential)
        self.store.upsert_credential(Credential(account_id=self.operator_account_id, kind="password", label="operator password (from WEAVER_ADMIN_PASSWORD)", secret_hash=hash_password(password), scopes=list(ALL_OPERATOR_SCOPES)))
        if current:
            # A changed password ends every existing console session.
            self.store.delete_sessions(account_id=self.operator_account_id)
        self._event("operator_password_set", username=self.settings.admin_username, account_id=self.operator_account_id, detail={"rotated": bool(current)})

    # ------------------------------------------------------------------ console sessions

    def login(self, username: str, password: str, *, ip: str | None, user_agent: str | None) -> tuple[str, Session]:
        if not self.settings.password_login_enabled:
            self._event("login_failure", username=username, ip=ip, detail={"reason": "password_login_off"})
            raise HTTPException(status_code=403, detail="Password sign-in is turned off; use single sign-on")
        self._enforce_lockout(username, ip, failure_kind="login_failure")
        account = self.store.get_account_by_username(username)
        credential = None
        if account is not None and account.provider == "weaver":
            credential = next((c for c in self.store.list_credentials(account_id=account.account_id, kind="password") if c.is_active()), None)
        if credential is None:
            verify_password(_DUMMY_PASSWORD_HASH, password)  # constant-ish timing for unknown users
            self._event("login_failure", username=username, ip=ip, detail={"reason": "unknown_user"})
            raise self._unauthorized("Invalid username or password")
        if not verify_password(credential.secret_hash, password):
            self._event("login_failure", username=username, account_id=account.account_id, ip=ip, detail={"reason": "bad_password"})
            raise self._unauthorized("Invalid username or password")

        self.store.touch_credential(credential.credential_id, datetime.now(UTC))
        return self._new_session(account.account_id, username, ip=ip, user_agent=user_agent)

    def login_sso(self, identity, *, ip: str | None, user_agent: str | None) -> tuple[str, Session]:
        """An allowlisted OIDC identity signs in as the single operator: the same session,
        CSRF token and events as a password login."""
        return self._new_session(self.operator_account_id, self.settings.admin_username, ip=ip, user_agent=user_agent, detail={"method": "oidc", "subject": identity.subject, "email": identity.email, "matched": identity.matched})

    def sso_failure(self, reason: str, *, ip: str | None) -> None:
        self._event("login_failure", ip=ip, detail={"method": "oidc", "reason": reason})

    def _new_session(self, account_id: str, username: str, *, ip: str | None, user_agent: str | None, detail: dict | None = None) -> tuple[str, Session]:
        now = datetime.now(UTC)
        raw_session_id = new_session_id()
        session = Session(session_hash=digest(raw_session_id), account_id=account_id, csrf_token=new_csrf_token(), created_at=now, expires_at=now + timedelta(hours=self.settings.session_ttl_hours), last_seen_at=now, ip=ip, user_agent=(user_agent or "")[:300] or None)
        self.store.insert_session(session)
        self.store.delete_sessions(expired_before=now)
        self._event("login_success", username=username, account_id=account_id, ip=ip, detail=detail)
        return raw_session_id, session

    def logout(self, principal: Principal, *, ip: str | None) -> None:
        if principal.session is not None:
            self.store.delete_session(principal.session.session_hash)
        self._event("logout", username=principal.username, account_id=principal.account_id, ip=ip)

    # ------------------------------------------------------------------ request authentication

    def resolve(self, request: Request) -> Principal | None:
        """Identify the caller, or return None when no credentials were presented.

        A malformed or wrong Authorization header is an error (401), not anonymous, and never
        falls back to the session cookie."""
        header = request.headers.get("authorization")
        if header:
            scheme, _, value = header.partition(" ")
            scheme = scheme.lower()
            if scheme == "bearer":
                return self._from_api_token(value.strip())
            if scheme == "basic":
                return self._from_basic(value.strip(), ip=_client_ip(request))
            raise self._unauthorized("Unsupported authorization scheme")
        cookie = request.cookies.get(SESSION_COOKIE)
        if cookie:
            return self._from_session(cookie)
        return None

    def require(self, request: Request, scope: str) -> Principal:
        principal = self.resolve(request)
        if principal is None:
            raise self._unauthorized("Authentication required", basic=scope == "carddav")
        if scope not in principal.scopes:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"Missing {scope} scope")
        if principal.via == "session" and request.method not in SAFE_METHODS:
            sent = request.headers.get(CSRF_HEADER, "")
            if not principal.session or not secrets.compare_digest(sent, principal.session.csrf_token):
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Missing or invalid CSRF token")
        if request.method not in SAFE_METHODS:
            self._identify(principal)
        return principal

    def _identify(self, principal: Principal) -> None:
        """Name the caller in the history of the contacts this request changes."""
        if principal.via == "session" or principal.credential_id is None:
            identify("you", principal.username)
            return
        credential = self.store.get_credential(principal.credential_id)
        identify("device" if principal.via == "app_password" else "agent", credential.label if credential else None)

    def _from_api_token(self, token: str) -> Principal:
        parsed = parse_api_token(token)
        credential = self.store.get_credential(parsed[0]) if parsed else None
        if credential is None or credential.kind != "api_token" or not credential.is_active() or not digest_matches(credential.secret_hash, token):
            raise self._unauthorized("Invalid or revoked API token")
        account = self.store.get_account(credential.account_id)
        if account is None:
            raise self._unauthorized("Invalid or revoked API token")
        self._touch(credential)
        return Principal(account_id=account.account_id, username=account.username, scopes=frozenset(credential.scopes), via="api_token", credential_id=credential.credential_id)

    def _from_basic(self, encoded: str, *, ip: str | None) -> Principal:
        try:
            username, password = base64.b64decode(encoded, validate=True).decode().split(":", 1)
        except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
            raise self._unauthorized("Malformed basic auth", basic=True) from exc
        self._enforce_lockout(username, ip, failure_kind="basic_failure")
        account = self.store.get_account_by_username(username)
        if account is not None:
            for credential in self.store.list_credentials(account_id=account.account_id, kind="app_password"):
                if credential.is_active() and digest_matches(credential.secret_hash, password):
                    self._touch(credential)
                    return Principal(account_id=account.account_id, username=account.username, scopes=frozenset(credential.scopes), via="app_password", credential_id=credential.credential_id)
        self._event("basic_failure", username=username, account_id=account.account_id if account else None, ip=ip)
        raise self._unauthorized("Invalid app password", basic=True)

    def _from_session(self, raw_session_id: str) -> Principal:
        session = self.store.get_session(digest(raw_session_id))
        now = datetime.now(UTC)
        if session is None or session.expires_at <= now:
            raise self._unauthorized("Session expired; sign in again")
        account = self.store.get_account(session.account_id)
        if account is None:
            raise self._unauthorized("Session expired; sign in again")
        if now - session.last_seen_at > _TOUCH_INTERVAL:
            self.store.touch_session(session.session_hash, now)
        return Principal(account_id=account.account_id, username=account.username, scopes=frozenset(ALL_OPERATOR_SCOPES) & frozenset(account.scopes), via="session", session=session)

    def _touch(self, credential: Credential) -> None:
        now = datetime.now(UTC)
        if credential.last_used_at is None or now - credential.last_used_at > _TOUCH_INTERVAL:
            self.store.touch_credential(credential.credential_id, now)

    # ------------------------------------------------------------------ lockout

    def _enforce_lockout(self, username: str, ip: str | None, *, failure_kind: str) -> None:
        """Console logins and CardDAV Basic auth are counted separately, so a phone retrying a
        revoked app password can't lock the operator out of the console (and vice versa)."""
        settings = self.settings
        window = timedelta(minutes=settings.login_window_minutes)
        now = datetime.now(UTC)
        since = now - window
        last_success = self.store.last_auth_event_time(kinds=("login_success",), username=username)
        if last_success and last_success > since:
            since = last_success
        failures = self.store.count_auth_events(kinds=(failure_kind,), since=since, username=username)
        ip_failures = self.store.count_auth_events(kinds=(failure_kind,), since=now - window, ip=ip) if ip else 0
        if failures >= settings.login_max_failures or ip_failures >= settings.login_max_failures * 4:
            self._event("lockout", username=username, ip=ip, detail={"channel": failure_kind, "failures": failures, "ip_failures": ip_failures})
            raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="Too many failed attempts; try again later", headers={"Retry-After": str(int(window.total_seconds()))})

    # ------------------------------------------------------------------ issuing credentials

    def create_api_token(self, account_id: str, label: str, scopes: list[str], *, expires_in_days: int | None = None, actor: Principal | None = None) -> IssuedCredential:
        account = self._account_or_404(account_id)
        credential = Credential(account_id=account_id, kind="api_token", label=label, secret_hash="", scopes=sorted(set(scopes)))
        if expires_in_days:
            credential.expires_at = credential.created_at + timedelta(days=expires_in_days)
        token = new_api_token(credential.credential_id)
        credential.secret_hash = digest(token)
        self.store.upsert_credential(credential)
        self._event("api_token_created", username=actor.username if actor else account.username, account_id=account_id, detail={"credential_id": credential.credential_id, "label": label, "scopes": credential.scopes})
        return IssuedCredential(**credential.model_dump(exclude={"secret_hash"}), secret=token, username=account.username)

    def create_app_password(self, account_id: str, label: str, *, actor: Principal | None = None, carddav_profile: str | None = None, carddav_write: bool = False) -> IssuedCredential:
        account = self._account_or_404(account_id)
        password = new_app_password()
        credential = Credential(account_id=account_id, kind="app_password", label=label, secret_hash=digest(password), scopes=["carddav"], carddav_profile=carddav_profile, carddav_write=carddav_write)
        self.store.upsert_credential(credential)
        self._event("app_password_created", username=actor.username if actor else account.username, account_id=account_id, detail={"credential_id": credential.credential_id, "label": label})
        return IssuedCredential(**credential.model_dump(exclude={"secret_hash"}), secret=password, username=account.username)

    def create_ics_feed(self, account_id: str, label: str, *, tag: str | None = None, actor: Principal | None = None) -> tuple[IssuedCredential, str]:
        """A read-only calendar feed of contact dates. Calendar apps can't send headers, so the
        secret is in the URL; it's shown once and can be revoked."""
        account = self._account_or_404(account_id)
        credential = Credential(account_id=account_id, kind="ics_feed", label=label, secret_hash="", scopes=["feed"], feed_tag=(tag or "").strip() or None)
        token = new_feed_token(credential.credential_id)
        credential.secret_hash = digest(token)
        self.store.upsert_credential(credential)
        self._event("ics_feed_created", username=actor.username if actor else account.username, account_id=account_id, detail={"credential_id": credential.credential_id, "label": label, "tag": credential.feed_tag})
        return IssuedCredential(**credential.model_dump(exclude={"secret_hash"}), secret=token, username=account.username), token

    def resolve_feed(self, token: str, *, ip: str | None) -> Credential | None:
        """The active feed this token opens, or None (the failure is logged, never the token)."""
        credential_id = parse_feed_token(token)
        credential = self.store.get_credential(credential_id) if credential_id else None
        if credential is None or credential.kind != "ics_feed" or not credential.is_active() or not digest_matches(credential.secret_hash, token):
            self._event("feed_failure", account_id=credential.account_id if credential else None, ip=ip, detail={"credential_id": credential_id} if credential_id else None)
            return None
        self._touch(credential)
        return credential

    def revoke_credential(self, credential_id: str, *, actor: Principal | None = None) -> Credential:
        credential = self.store.get_credential(credential_id)
        if credential is None or credential.kind == "password":
            raise HTTPException(status_code=404, detail="Credential not found")
        if credential.revoked_at is None:
            credential.revoked_at = datetime.now(UTC)
            self.store.upsert_credential(credential)
            self._event("credential_revoked", username=actor.username if actor else None, account_id=credential.account_id, detail={"credential_id": credential_id, "kind": credential.kind, "label": credential.label})
        return credential

    def _account_or_404(self, account_id: str) -> AccountConfig:
        account = self.store.get_account(account_id)
        if account is None:
            raise HTTPException(status_code=404, detail="Account not found")
        return account

    # ------------------------------------------------------------------ integration secrets

    @property
    def secret_box(self) -> SecretBox:
        if self._secret_box is None:
            key = self.settings.secret_key
            if not key:
                if not self.settings.is_development:
                    raise RuntimeError("WEAVER_SECRET_KEY is required outside local/test")
                key = load_or_create_dev_secret_key(DEV_SECRET_KEY_PATH)
            self._secret_box = SecretBox(key)
        return self._secret_box

    def protect_account(self, account: AccountConfig) -> AccountConfig:
        """Prepare an integration account for storage: the secret is encrypted, never kept in plaintext."""
        if account.provider == "weaver" and account.secret_value:
            raise HTTPException(status_code=400, detail="Operator passwords come from WEAVER_ADMIN_PASSWORD; issue API tokens or app passwords instead")
        if account.secret_value and not is_encrypted(account.secret_value):
            account.secret_value = self.secret_box.encrypt(account.secret_value)
            account.secret_ref = "db-encrypted"
        return account

    def reveal_secret(self, account: AccountConfig) -> str | None:
        """Plaintext secret for an integration call. Supports `env:NAME` refs and encrypted values."""
        if account.secret_ref and account.secret_ref.startswith("env:"):
            return os.getenv(account.secret_ref[4:])
        if account.secret_value:
            return self.secret_box.decrypt(account.secret_value)
        return None

    def encrypt_plaintext_integration_secrets(self) -> int:
        changed = 0
        for account in self.store.list_accounts():
            if account.provider == "weaver":
                if account.secret_value:  # plaintext rows from old versions, not yet cleared by the migration
                    account.secret_value = None
                    self.store.upsert_account(account)
                    changed += 1
                continue
            if account.secret_value and not is_encrypted(account.secret_value):
                self.store.upsert_account(self.protect_account(account))
                changed += 1
        if changed:
            logger.warning("Secured %d stored secret(s) that were in plaintext", changed)
        return changed

    # ------------------------------------------------------------------ helpers

    def _event(self, kind: str, *, username: str | None = None, account_id: str | None = None, ip: str | None = None, detail: dict | None = None) -> None:
        self.store.record_auth_event(AuthEvent(kind=kind, username=username, account_id=account_id, ip=ip, detail=detail or {}))

    def _unauthorized(self, detail: str, *, basic: bool = False) -> AuthError:
        challenge = f'Basic realm="{self.settings.carddav_realm}", charset="UTF-8"' if basic else 'Bearer realm="weaver"'
        return AuthError(status_code=status.HTTP_401_UNAUTHORIZED, detail=detail, headers={"WWW-Authenticate": challenge})


def _client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None
