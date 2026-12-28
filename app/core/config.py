from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]
DEFAULT_DATABASE_URL = f"sqlite+pysqlite:///{BASE_DIR / 'data' / 'weaver.db'}"
DEV_SECRET_KEY_PATH = BASE_DIR / "data" / ".weaver-secret-key"

# Environments where convenience defaults (known admin password, generated secret key, API docs) are allowed.
DEVELOPMENT_ENVIRONMENTS = frozenset({"local", "test"})
LOCAL_DEFAULT_ADMIN_PASSWORD = "admin-secret"


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


class ConfigurationError(RuntimeError):
    """The configuration is unsafe for this environment; Weaver refuses to start."""


@dataclass(slots=True)
class Settings:
    environment: str = "local"
    weaver_tenant_slug: str = "default"
    weaver_base_url: str = "http://localhost:8000"
    admin_username: str = "admin"
    # The operator password. The environment is authoritative: it is hashed (argon2id) into the
    # database at startup and re-hashed whenever it changes. Never stored in plaintext.
    admin_password: str | None = None
    carddav_realm: str = "Weaver CardDAV"
    database_url: str = DEFAULT_DATABASE_URL
    # Region used to interpret phone numbers written without a country code (ISO 3166 alpha-2).
    default_region: str = "US"
    # Run Alembic migrations on startup. Convenient for the single-container deployment; turn off
    # when migrations are run as a separate deploy step.
    auto_migrate: bool = True
    # Encrypts integration secrets at rest. Required outside local/test.
    secret_key: str | None = None
    session_ttl_hours: int = 24 * 14
    # Failed logins (or Basic auth attempts) per username inside the window before it is locked out.
    login_max_failures: int = 5
    login_window_minutes: int = 15
    # Requests per minute per client IP on the public ICS feed route.
    feed_rate_per_minute: int = 30
    # The time zone "today" is in for upcoming dates (IANA name, e.g. America/New_York).
    timezone: str = "UTC"
    # In-process job scheduler (WEAVER_SCHEDULER=off to run it on only one replica, or not at all).
    scheduler_enabled: bool = True
    auto_merge: bool = True
    scheduler_tick_seconds: float = 30
    # How long a worker owns a running job before another may take it over.
    job_lease_minutes: int = 10
    # Microsoft sign-in: one Entra app registration (see docs/Microsoft-Sync.md). The tenant is the
    # default authority for /integrations/microsoft/connect ("organizations" = any work account).
    microsoft_client_id: str | None = None
    microsoft_client_secret: str | None = None
    microsoft_tenant: str = "organizations"
    # "live" talks to graph.microsoft.com; "fake" uses an in-memory mailbox per account (local/test only).
    graph_transport: str = "live"
    # Google sign-in: one OAuth client from a Google Cloud project (see docs/Google-Sync.md).
    google_client_id: str | None = None
    google_client_secret: str | None = None
    # "live" talks to people.googleapis.com; "fake" uses an in-memory account per Weaver account (local/test only).
    google_transport: str = "live"
    # Reminder notifications. Every configured channel gets each reminder; with none
    # configured nothing is sent. Secrets come from the environment and are never logged.
    ntfy_url: str | None = None  # a topic URL, e.g. https://ntfy.sh/my-weaver-topic
    ntfy_token: str | None = None
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_tls: str = "starttls"  # starttls | ssl | none
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_from: str | None = None
    smtp_to: str | None = None  # comma-separated
    matrix_homeserver: str | None = None  # e.g. https://matrix.example.org
    matrix_token: str | None = None
    matrix_room: str | None = None  # a room id, e.g. !abc123:example.org
    # A daily summary at this local hour (0-23, WEAVER_TIMEZONE); unset: no digest.
    notify_digest_hour: int | None = None
    # Webhooks: private, loopback and link-local addresses are refused unless listed here
    # (comma-separated hosts or CIDRs, e.g. "10.0.0.0/8,n8n.lan"). A webhook is turned off after
    # this many failed attempts in a row.
    webhook_allowlist: str = ""
    # Backups: where the backup volume is mounted (read-only) to list and download dumps.
    backup_dir: str | None = None
    webhook_disable_after: int = 10
    # OIDC single sign-on (docs/Single-Sign-On.md): all three of issuer, client id and allowed must be set.
    # The password login stays as break-glass unless WEAVER_PASSWORD_LOGIN=off.
    oidc_issuer: str | None = None
    oidc_client_id: str | None = None
    oidc_client_secret: str | None = None  # unset for a public client (PKCE only)
    oidc_allowed: str = ""  # comma-separated subjects or verified emails that may sign in
    oidc_scopes: str = "openid email profile"
    oidc_name: str = "single sign-on"  # the button says "Sign in with <name>"
    password_login: bool = True
    # Logging: "json" (one object per line, with request IDs) or "text". Default: json outside local/test.
    log_format: str = ""
    log_level: str = "INFO"

    @property
    def microsoft_redirect_uri(self) -> str:
        return self.weaver_base_url.rstrip("/") + "/integrations/microsoft/callback"

    @property
    def google_redirect_uri(self) -> str:
        return self.weaver_base_url.rstrip("/") + "/integrations/google/callback"

    @property
    def oidc_configured(self) -> bool:
        return bool(self.oidc_issuer and self.oidc_client_id and self.oidc_allowed.strip())

    @property
    def password_login_enabled(self) -> bool:
        """WEAVER_PASSWORD_LOGIN=off only counts once single sign-on is set up: never a lockout."""
        return self.password_login or not self.oidc_configured

    @property
    def is_development(self) -> bool:
        return self.environment in DEVELOPMENT_ENVIRONMENTS

    @property
    def effective_log_format(self) -> str:
        return self.log_format or ("text" if self.is_development else "json")

    @property
    def cookie_secure(self) -> bool:
        return self.weaver_base_url.startswith("https://")

    def effective_admin_password(self) -> str:
        if self.admin_password:
            return self.admin_password
        if self.is_development:
            return LOCAL_DEFAULT_ADMIN_PASSWORD
        raise ConfigurationError("WEAVER_ADMIN_PASSWORD must be set")


def get_settings() -> Settings:
    return Settings(
        environment=os.getenv("WEAVER_ENV", "local"),
        weaver_tenant_slug=os.getenv("WEAVER_TENANT_SLUG", "default"),
        weaver_base_url=os.getenv("WEAVER_BASE_URL", "http://localhost:8000"),
        admin_username=os.getenv("WEAVER_ADMIN_USERNAME", "admin"),
        admin_password=os.getenv("WEAVER_ADMIN_PASSWORD") or None,
        carddav_realm=os.getenv("WEAVER_CARDDAV_REALM", "Weaver CardDAV"),
        database_url=os.getenv("WEAVER_DATABASE_URL") or DEFAULT_DATABASE_URL,
        default_region=os.getenv("WEAVER_DEFAULT_REGION", "US").upper(),
        auto_migrate=_env_bool("WEAVER_AUTO_MIGRATE", True),
        secret_key=os.getenv("WEAVER_SECRET_KEY") or None,
        session_ttl_hours=int(os.getenv("WEAVER_SESSION_TTL_HOURS", str(24 * 14))),
        scheduler_enabled=_env_bool("WEAVER_SCHEDULER", True),
        auto_merge=_env_bool("WEAVER_AUTO_MERGE", True),
        scheduler_tick_seconds=float(os.getenv("WEAVER_SCHEDULER_TICK_SECONDS", "30")),
        job_lease_minutes=int(os.getenv("WEAVER_JOB_LEASE_MINUTES", "10")),
        microsoft_client_id=os.getenv("WEAVER_MS_CLIENT_ID") or None,
        microsoft_client_secret=os.getenv("WEAVER_MS_CLIENT_SECRET") or None,
        microsoft_tenant=os.getenv("WEAVER_MS_TENANT", "organizations"),
        graph_transport=os.getenv("WEAVER_GRAPH_TRANSPORT", "live").lower(),
        google_client_id=os.getenv("WEAVER_GOOGLE_CLIENT_ID") or None,
        google_client_secret=os.getenv("WEAVER_GOOGLE_CLIENT_SECRET") or None,
        google_transport=os.getenv("WEAVER_GOOGLE_TRANSPORT", "live").lower(),
        feed_rate_per_minute=int(os.getenv("WEAVER_FEED_RATE_PER_MINUTE", "30")),
        timezone=os.getenv("WEAVER_TIMEZONE", "UTC"),
        ntfy_url=os.getenv("WEAVER_NTFY_URL") or None,
        ntfy_token=os.getenv("WEAVER_NTFY_TOKEN") or None,
        smtp_host=os.getenv("WEAVER_SMTP_HOST") or None,
        smtp_port=int(os.getenv("WEAVER_SMTP_PORT") or "587"),
        smtp_tls=(os.getenv("WEAVER_SMTP_TLS") or "starttls").lower(),
        smtp_username=os.getenv("WEAVER_SMTP_USERNAME") or None,
        smtp_password=os.getenv("WEAVER_SMTP_PASSWORD") or None,
        smtp_from=os.getenv("WEAVER_SMTP_FROM") or None,
        smtp_to=os.getenv("WEAVER_SMTP_TO") or None,
        matrix_homeserver=os.getenv("WEAVER_MATRIX_HOMESERVER") or None,
        matrix_token=os.getenv("WEAVER_MATRIX_TOKEN") or None,
        matrix_room=os.getenv("WEAVER_MATRIX_ROOM") or None,
        notify_digest_hour=int(os.environ["WEAVER_NOTIFY_DIGEST_HOUR"]) if os.getenv("WEAVER_NOTIFY_DIGEST_HOUR") else None,
        webhook_allowlist=os.getenv("WEAVER_WEBHOOK_ALLOWLIST", ""),
        backup_dir=os.getenv("WEAVER_BACKUP_DIR") or None,
        oidc_issuer=os.getenv("WEAVER_OIDC_ISSUER") or None,
        oidc_client_id=os.getenv("WEAVER_OIDC_CLIENT_ID") or None,
        oidc_client_secret=os.getenv("WEAVER_OIDC_CLIENT_SECRET") or None,
        oidc_allowed=os.getenv("WEAVER_OIDC_ALLOWED", ""),
        oidc_scopes=os.getenv("WEAVER_OIDC_SCOPES", "openid email profile"),
        oidc_name=os.getenv("WEAVER_OIDC_NAME", "single sign-on"),
        password_login=os.getenv("WEAVER_PASSWORD_LOGIN", "on").strip().lower() not in ("off", "false", "0", "no"),
        webhook_disable_after=max(1, int(os.getenv("WEAVER_WEBHOOK_DISABLE_AFTER", "10"))),
        log_format=os.getenv("WEAVER_LOG_FORMAT", "").lower(),
        log_level=os.getenv("WEAVER_LOG_LEVEL", "INFO"),
    )


def validate_for_startup(settings: Settings) -> list[str]:
    """Raise ConfigurationError for unsafe production settings; return warnings for development."""
    from app.core.security import KNOWN_DEFAULT_PASSWORDS, MIN_PRODUCTION_PASSWORD_LENGTH, MIN_SECRET_KEY_LENGTH

    password = settings.admin_password or ""
    if settings.is_development:
        warnings = []
        if not settings.admin_password or password in KNOWN_DEFAULT_PASSWORDS:
            warnings.append(f"Using a well-known admin password in {settings.environment!r}; set WEAVER_ADMIN_PASSWORD before exposing Weaver")
        return warnings

    problems = []
    if settings.graph_transport != "live":
        problems.append("WEAVER_GRAPH_TRANSPORT=fake is for local development and tests only")
    if settings.google_transport != "live":
        problems.append("WEAVER_GOOGLE_TRANSPORT=fake is for local development and tests only")
    if not password or password.lower() in KNOWN_DEFAULT_PASSWORDS or password.lower().startswith("change-me"):
        problems.append("WEAVER_ADMIN_PASSWORD is unset or a well-known default")
    elif len(password) < MIN_PRODUCTION_PASSWORD_LENGTH:
        problems.append(f"WEAVER_ADMIN_PASSWORD must be at least {MIN_PRODUCTION_PASSWORD_LENGTH} characters")
    if not settings.secret_key or len(settings.secret_key) < MIN_SECRET_KEY_LENGTH or settings.secret_key.lower().startswith("change-me"):
        problems.append(f"WEAVER_SECRET_KEY must be set (at least {MIN_SECRET_KEY_LENGTH} characters)")
    if "change-me" in settings.database_url:
        problems.append("the database password is still the .env.example placeholder")
    if problems:
        raise ConfigurationError(f"Refusing to start in {settings.environment!r}: " + "; ".join(problems))
    return []
