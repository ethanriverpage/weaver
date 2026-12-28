from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from pydantic import Field

from app.schemas.base import Schema

Scope = Literal["read", "write", "admin", "carddav"]
ALL_OPERATOR_SCOPES: tuple[Scope, ...] = ("read", "write", "admin")
CredentialKind = Literal["password", "api_token", "app_password", "ics_feed"]


class Credential(Schema):
    credential_id: str = Field(default_factory=lambda: uuid4().hex[:16])
    account_id: str
    kind: CredentialKind
    label: str
    secret_hash: str = Field(repr=False)
    scopes: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    last_used_at: datetime | None = None
    expires_at: datetime | None = None
    revoked_at: datetime | None = None
    # App passwords only: force this device's vCard profile ("apple" | "generic"); None = detect.
    carddav_profile: str | None = None
    # App passwords only: the device may PUT and DELETE cards. Read-only by default.
    carddav_write: bool = False
    # ICS feeds only: only contacts with this tag (case-insensitive); None = everyone.
    feed_tag: str | None = None

    def is_active(self, now: datetime | None = None) -> bool:
        now = now or datetime.now(UTC)
        return self.revoked_at is None and (self.expires_at is None or self.expires_at > now)


class CredentialView(Schema):
    """A credential as the API shows it: never includes the hash."""

    credential_id: str
    account_id: str
    kind: CredentialKind
    label: str
    scopes: list[str]
    created_at: datetime
    last_used_at: datetime | None = None
    expires_at: datetime | None = None
    revoked_at: datetime | None = None
    carddav_profile: str | None = None
    carddav_write: bool = False
    feed_tag: str | None = None

    @classmethod
    def of(cls, credential: Credential) -> CredentialView:
        return cls.model_validate(credential.model_dump(exclude={"secret_hash"}))


class IssuedCredential(CredentialView):
    """Returned exactly once, when a token or app password is created."""

    secret: str
    username: str


class Session(Schema):
    session_hash: str
    account_id: str
    csrf_token: str
    created_at: datetime
    expires_at: datetime
    last_seen_at: datetime
    ip: str | None = None
    user_agent: str | None = None


class AuthEvent(Schema):
    id: int | None = None
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    kind: str
    username: str | None = None
    account_id: str | None = None
    ip: str | None = None
    detail: dict[str, Any] = Field(default_factory=dict)


class LoginRequest(Schema):
    username: str
    password: str


class ApiTokenRequest(Schema):
    label: str = Field(min_length=1, max_length=100)
    scopes: list[Literal["read", "write", "admin"]] = Field(min_length=1)
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)


CardDAVProfile = Literal["apple", "generic"]


class AppPasswordRequest(Schema):
    label: str = Field(min_length=1, max_length=100, description="The device, e.g. 'My iPhone'")
    carddav_profile: CardDAVProfile | None = Field(default=None, description="Always serve this device vCard 3.0 for Apple (`apple`) or vCard 4.0 (`generic`); default: detect from its User-Agent")
    carddav_write: bool = Field(default=False, description="Let this device edit, add and delete contacts (deletes become reviews). Read-only by default")


class IcsFeedRequest(Schema):
    label: str = Field(min_length=1, max_length=100, description="Where the feed is used, e.g. 'iPhone calendar'")
    tag: str | None = Field(default=None, max_length=200, description="Only the dates of contacts with this tag; default: everyone")


class IssuedFeed(IssuedCredential):
    """A new ICS feed: `url` holds the secret and is shown once, in this response only."""

    url: str


class AppPasswordUpdate(Schema):
    carddav_profile: CardDAVProfile | None = None
    carddav_write: bool | None = None
