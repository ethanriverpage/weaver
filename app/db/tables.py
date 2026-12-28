"""Database schema (SQLAlchemy Core). This module is the head state of the Alembic migrations.

Any change here needs a matching migration in ``app/db/migrations/versions``.
``tests/test_migrations.py`` fails if the two drift apart.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import JSON, Boolean, Column, DateTime, Index, Integer, MetaData, String, Table, Text, func
from sqlalchemy import false as sa_false
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.types import TypeDecorator

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "pk": "pk_%(table_name)s",
}

metadata = MetaData(naming_convention=NAMING_CONVENTION)


class UTCDateTime(TypeDecorator):
    """Timezone-aware UTC datetimes on every backend.

    SQLite has no timezone support and hands back naive values; Postgres hands back aware ones.
    This type stores UTC and always returns aware UTC, so the rest of the app never compares
    naive and aware datetimes.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        value = value.astimezone(UTC)
        return value.replace(tzinfo=None) if dialect.name == "sqlite" else value

    def process_result_value(self, value: datetime | None, dialect):
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def JsonType():  # noqa: N802 - reads like a type at call sites
    """JSON everywhere, JSONB on Postgres (indexable, compact)."""
    return JSON().with_variant(JSONB(), "postgresql")


contacts_table = Table(
    "contacts",
    metadata,
    Column("contact_id", String, primary_key=True),
    Column("display_name", String, index=True),
    Column("primary_email", String, index=True),
    Column("primary_phone", String, index=True),
    Column("canonical_json", JsonType(), nullable=False),
    Column("created_at", UTCDateTime(), nullable=False),
    Column("updated_at", UTCDateTime(), nullable=False),
    Column("imported_at", UTCDateTime(), server_default=func.now(), nullable=False),
    # active | merged | deleted. Lists and CardDAV only show active contacts.
    Column("retention_state", String, nullable=False, server_default="active", index=True),
    Column("merged_into", String, index=True),
    # Value of the global change counter at this contact's last write (CardDAV sync-collection).
    Column("sync_seq", Integer, nullable=False, server_default="0", index=True),
    # Folded text of every searchable value (see app.core.identifiers.search_text).
    Column("search_text", Text, nullable=False, server_default=""),
    # Folded text of the contact's interactions and journal entries, kept apart so a
    # contact write doesn't have to read them and an interaction write doesn't touch sync_seq.
    Column("activity_text", Text, nullable=False, server_default=""),
    # When the latest interaction happened: "last contacted", keep-in-touch.
    Column("last_interaction_at", UTCDateTime(), index=True),
    # Keep in touch: be in touch at least every N days. CRM state, never synced.
    Column("keep_in_touch_days", Integer),
    # Archive: CRM state, not deletion. Set on its own, never bumps sync_seq.
    Column("archived_at", UTCDateTime()),
)

# Named monotonically increasing counters. "contacts" is bumped, under a row lock, in the same
# transaction as every contact write, so commit order and counter order agree.
sync_state_table = Table(
    "sync_state",
    metadata,
    Column("name", String, primary_key=True),
    Column("value", Integer, nullable=False),
)

address_books_table = Table(
    "address_books",
    metadata,
    Column("book_id", String, primary_key=True),
    Column("display_name", String, nullable=False),
    Column("tag", String),
    Column("description", String),
    Column("created_at", UTCDateTime(), nullable=False),
)

source_records_table = Table(
    "contact_source_records",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("contact_id", String, index=True, nullable=False),
    Column("source", String, nullable=False),
    Column("source_record_id", String, nullable=False),
    Column("raw_payload", String, nullable=False),
    Column("imported_at", UTCDateTime(), nullable=False),
    Column("etag", String),
    Column("change_key", String),
    Column("sync_cursor", String),
    Column("metadata_json", JsonType(), nullable=False, default=dict),
    # One contact per source record: ingestion upserts by this key.
    Index("ix_contact_source_records_source_key", "source", "source_record_id", unique=True),
)

source_record_revisions_table = Table(
    "source_record_revisions",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("source", String, nullable=False),
    Column("source_record_id", String, nullable=False),
    Column("content_hash", String, nullable=False),  # SHA-256 of raw_payload
    Column("raw_payload", String, nullable=False),
    Column("first_seen_at", UTCDateTime(), nullable=False),
    Column("last_seen_at", UTCDateTime(), nullable=False),
    Index("ix_source_record_revisions_key_hash", "source", "source_record_id", "content_hash", unique=True),
)

# Every state a contact has been in (see app.core.history_store). Kept when the contact goes.
contact_versions_table = Table(
    "contact_versions",
    metadata,
    Column("version_id", Integer, primary_key=True, autoincrement=True),
    Column("contact_id", String, index=True, nullable=False),
    Column("recorded_at", UTCDateTime(), nullable=False),
    # baseline | created | updated | deleted | restored | reverted | merged | merged_into | unmerged
    Column("action", String, nullable=False),
    Column("origin", String, nullable=False),  # you | agent | device | sync | system
    Column("actor", String),
    Column("source", String),
    Column("sync_run_id", String, index=True),
    Column("note", Text),
    Column("snapshot_json", JsonType(), nullable=False),
)

# Images in contact versions, once each: a contact's photo rarely changes with the rest of it.
contact_version_photos_table = Table(
    "contact_version_photos",
    metadata,
    Column("photo_hash", String, primary_key=True),  # SHA-256 of the base64 image (or its URI)
    Column("payload_json", JsonType(), nullable=False),
)

raw_fields_table = Table(
    "contact_raw_fields",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("contact_id", String, index=True, nullable=False),
    Column("group_name", String),
    Column("field_name", String, nullable=False),
    Column("params_json", JsonType(), nullable=False),
    Column("field_value", String, nullable=False),
    Column("line", String, nullable=False),
    Column("source", String),
    Column("source_record_id", String),
)

media_table = Table(
    "contact_media",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("contact_id", String, index=True, nullable=False),
    Column("media_kind", String, nullable=False),
    Column("payload_json", JsonType(), nullable=False),
)

conflicts_table = Table(
    "contact_conflicts",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("contact_id", String, index=True, nullable=False),
    Column("conflict_id", String, nullable=False, unique=True),
    Column("field_name", String, nullable=False),
    Column("values_json", JsonType(), nullable=False),
    Column("reason", String, nullable=False),
    Column("winner_source", String),
    Column("value_sources_json", JsonType()),
    Column("status", String, nullable=False, index=True),
    Column("resolution_note", String),
    Column("resolved_at", UTCDateTime()),
    Column("resolved_by", String),
)

tombstones_table = Table(
    "contact_tombstones",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("contact_id", String, index=True, nullable=False),
    Column("source", String, nullable=False),
    Column("source_record_id", String, nullable=False),
    Column("source_deleted_at", UTCDateTime(), nullable=False),
    Column("source_deleted_by_sync_run", String),
    Column("weaver_retention_state", String, nullable=False),
)

identifiers_table = Table(
    "contact_identifiers",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("contact_id", String, index=True, nullable=False),
    Column("kind", String, nullable=False),  # "email" | "phone"
    Column("value", String, nullable=False),  # lowercased email / E.164 phone
    Index("ix_contact_identifiers_kind_value", "kind", "value"),
)

shared_identifiers_table = Table(
    "shared_identifiers",
    metadata,
    Column("kind", String, primary_key=True),  # "email" | "phone"
    Column("value", String, primary_key=True),  # normalized, as in contact_identifiers
    Column("note", String),
    Column("created_at", UTCDateTime(), nullable=False),
)

sync_runs_table = Table(
    "sync_runs",
    metadata,
    Column("sync_run_id", String, primary_key=True),
    Column("source_system", String, nullable=False),
    Column("direction", String, nullable=False),
    Column("started_at", UTCDateTime(), nullable=False),
    Column("completed_at", UTCDateTime()),
    Column("status", String, nullable=False),
    Column("cursor", String),
    Column("delta_token", String),
    Column("records_seen", Integer, nullable=False, default=0),
    Column("records_created", Integer, nullable=False, default=0),
    Column("records_updated", Integer, nullable=False, default=0),
    Column("records_conflicted", Integer, nullable=False, default=0),
    Column("records_tombstoned", Integer, nullable=False, default=0),
    Column("error_summary", String),
    Column("config_json", JsonType(), nullable=False, default=dict),
)

sync_run_items_table = Table(
    "sync_run_items",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("item_id", String, nullable=False),
    Column("sync_run_id", String, index=True, nullable=False),
    Column("source_record_id", String, nullable=False),
    Column("contact_id", String),
    Column("status", String, nullable=False),
    Column("action", String, nullable=False),
    Column("detail_json", JsonType(), nullable=False, default=dict),
    Column("created_at", UTCDateTime(), nullable=False),
)

sync_jobs_table = Table(
    "sync_jobs",
    metadata,
    Column("job_id", String, primary_key=True),
    Column("name", String, nullable=False),
    Column("source_system", String, nullable=False),
    Column("direction", String, nullable=False),
    Column("enabled", Integer, nullable=False, default=1),
    Column("schedule_minutes", Integer, nullable=False, default=60),
    Column("config_json", JsonType(), nullable=False, default=dict),
    Column("last_run_at", UTCDateTime()),
    Column("next_run_at", UTCDateTime()),
    Column("locked_at", UTCDateTime()),
    Column("lease_expires_at", UTCDateTime()),
    Column("locked_by", String),
    Column("attempts", Integer, nullable=False, server_default="0"),
    Column("max_attempts", Integer, nullable=False, server_default="5"),
    Column("last_error", String),
    Column("created_at", UTCDateTime(), nullable=False),
    Column("updated_at", UTCDateTime(), nullable=False),
    # What the job's runner carries between runs (e.g. the Graph deltaLink). Not user config.
    Column("state_json", JsonType(), nullable=False, server_default="{}"),
)

# Sign-ins in progress (OAuth auth-code + PKCE): created by /connect, consumed once by /callback.
oauth_flows_table = Table(
    "oauth_flows",
    metadata,
    Column("state", String, primary_key=True),
    Column("provider", String, nullable=False),
    Column("code_verifier", String, nullable=False),
    Column("data_json", JsonType(), nullable=False, default=dict),
    Column("created_at", UTCDateTime(), nullable=False),
)

merge_events_table = Table(
    "merge_events",
    metadata,
    Column("merge_event_id", String, primary_key=True),
    Column("winner_id", String, nullable=False, index=True),
    Column("loser_ids_json", JsonType(), nullable=False),
    Column("snapshots_json", JsonType(), nullable=False),
    Column("merged_at", UTCDateTime(), nullable=False),
    Column("actor", String),
    Column("review_id", String),
    Column("unmerged_at", UTCDateTime()),
    Column("unmerged_by", String),
    # contact_id -> {"interactions": [...], "journal": [...]} the contact was linked to before the
    # merge, so unmerge can give each its own again.
    Column("links_json", JsonType()),
)

sync_job_runs_table = Table(
    "sync_job_runs",
    metadata,
    Column("job_run_id", String, primary_key=True),
    Column("job_id", String, index=True, nullable=False),
    Column("sync_run_id", String),
    Column("started_at", UTCDateTime(), nullable=False),
    Column("completed_at", UTCDateTime()),
    Column("status", String, nullable=False),
    Column("trigger", String, nullable=False),
    Column("records_seen", Integer, nullable=False, default=0),
    Column("records_changed", Integer, nullable=False, default=0),
    Column("error_summary", String),
    Column("metadata_json", JsonType(), nullable=False, default=dict),
)

review_queue_table = Table(
    "review_queue_items",
    metadata,
    Column("review_id", String, primary_key=True),
    Column("review_type", String, nullable=False),
    Column("state", String, nullable=False, index=True),
    Column("reason", String, nullable=False),
    Column("related_contact_ids_json", JsonType(), nullable=False, default=list),
    Column("related_conflict_id", String, index=True),
    Column("related_sync_run_id", String),
    Column("chosen_action", String),
    Column("actor", String),
    Column("resolution_note", String),
    Column("payload_json", JsonType(), nullable=False, default=dict),
    Column("created_at", UTCDateTime(), nullable=False),
    Column("updated_at", UTCDateTime(), nullable=False),
    Column("resolved_at", UTCDateTime()),
)

tenants_table = Table(
    "tenant_configs",
    metadata,
    Column("tenant_id", String, primary_key=True),
    Column("name", String, nullable=False),
    Column("integrations_json", JsonType(), nullable=False, default=dict),
    Column("created_at", UTCDateTime(), nullable=False),
    Column("updated_at", UTCDateTime(), nullable=False),
)

accounts_table = Table(
    "account_configs",
    metadata,
    Column("account_id", String, primary_key=True),
    Column("tenant_id", String, index=True, nullable=False),
    Column("provider", String, nullable=False),
    Column("username", String, unique=True, nullable=False),
    Column("auth_mode", String, nullable=False),
    Column("secret_ref", String),
    Column("secret_value", String),
    Column("scopes_json", JsonType(), nullable=False, default=list),
    Column("metadata_json", JsonType(), nullable=False, default=dict),
    Column("created_at", UTCDateTime(), nullable=False),
    Column("updated_at", UTCDateTime(), nullable=False),
)

credentials_table = Table(
    "credentials",
    metadata,
    Column("credential_id", String, primary_key=True),
    Column("account_id", String, index=True, nullable=False),
    Column("kind", String, nullable=False),  # "password" | "api_token" | "app_password" | "ics_feed"
    Column("label", String, nullable=False),
    # argon2id hash for "password"; SHA-256 hex digest for generated secrets.
    Column("secret_hash", String, nullable=False),
    Column("scopes_json", JsonType(), nullable=False, default=list),
    Column("created_at", UTCDateTime(), nullable=False),
    Column("last_used_at", UTCDateTime()),
    Column("expires_at", UTCDateTime()),
    Column("revoked_at", UTCDateTime()),
    Column("carddav_profile", String),
    Column("carddav_write", Boolean, nullable=False, default=False, server_default=sa_false()),
    Column("feed_tag", String),  # ics_feed only
)

sessions_table = Table(
    "sessions",
    metadata,
    Column("session_hash", String, primary_key=True),  # SHA-256 of the cookie value; the raw id is never stored
    Column("account_id", String, index=True, nullable=False),
    Column("csrf_token", String, nullable=False),
    Column("created_at", UTCDateTime(), nullable=False),
    Column("expires_at", UTCDateTime(), nullable=False),
    Column("last_seen_at", UTCDateTime(), nullable=False),
    Column("ip", String),
    Column("user_agent", String),
)

auth_events_table = Table(
    "auth_events",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("occurred_at", UTCDateTime(), nullable=False, index=True),
    Column("kind", String, nullable=False),
    Column("username", String, index=True),
    Column("account_id", String),
    Column("ip", String),
    Column("detail_json", JsonType(), nullable=False, default=dict),
)

# Interactions and journal entries. Weaver-only: never exported. The link tables
# let one interaction or entry be about several people; a journal entry may be about none.
interactions_table = Table(
    "interactions",
    metadata,
    Column("interaction_id", String, primary_key=True),
    Column("kind", String, nullable=False),
    Column("title", String),
    Column("summary", Text, nullable=False, server_default=""),
    Column("location", String),
    Column("occurred_at", UTCDateTime(), nullable=False, index=True),
    Column("ends_at", UTCDateTime()),
    Column("logged_at", UTCDateTime(), nullable=False),
    Column("logged_by", String, nullable=False),
    Column("source", String, nullable=False),
    Column("external_id", String),
    # A connector logs each of its events once. NULLs don't collide.
    Index("ix_interactions_source_external_id", "source", "external_id", unique=True),
)

interaction_contacts_table = Table(
    "interaction_contacts",
    metadata,
    Column("interaction_id", String, primary_key=True),
    Column("contact_id", String, primary_key=True, index=True),
)

journal_entries_table = Table(
    "journal_entries",
    metadata,
    Column("entry_id", String, primary_key=True),
    Column("body", Text, nullable=False),
    Column("occurred_at", UTCDateTime(), nullable=False, index=True),
    Column("created_at", UTCDateTime(), nullable=False),
    Column("updated_at", UTCDateTime(), nullable=False),
    Column("author", String, nullable=False),
)

journal_contacts_table = Table(
    "journal_contacts",
    metadata,
    Column("entry_id", String, primary_key=True),
    Column("contact_id", String, primary_key=True, index=True),
)

# Reminders. Weaver-only; contact_id is null for a general reminder.
reminders_table = Table(
    "reminders",
    metadata,
    Column("reminder_id", String, primary_key=True),
    Column("contact_id", String, index=True),
    Column("message", String, nullable=False),
    Column("due_at", UTCDateTime(), nullable=False, index=True),
    Column("recurrence", String, nullable=False),
    Column("rrule", String),
    Column("recur_from", String, nullable=False),
    Column("anchor_at", UTCDateTime(), nullable=False),
    Column("completed_at", UTCDateTime(), index=True),
    Column("last_completed_at", UTCDateTime()),
    Column("snoozed_until", UTCDateTime()),
    Column("last_notified_at", UTCDateTime()),
    Column("created_at", UTCDateTime(), nullable=False),
    Column("updated_at", UTCDateTime(), nullable=False),
    Column("created_by", String, nullable=False),
)

# Linked relationships: a contact's relationship item (identified by its label and value,
# `rel_key`) points at another contact. Weaver-only: the relationship's text still syncs, the
# link never does, and it survives re-imports because it isn't part of the synced item.
relationship_links_table = Table(
    "relationship_links",
    metadata,
    Column("link_id", String, primary_key=True),
    Column("contact_id", String, nullable=False, index=True),
    Column("rel_key", String, nullable=False),
    Column("label", String),
    Column("value", String, nullable=False),
    Column("target_id", String, nullable=False, index=True),
    Column("created_at", UTCDateTime(), nullable=False),
    Column("created_by", String, nullable=False),
)

# Webhooks: where to POST which events, and an outbox of deliveries written in the same
# transaction as the change they report.
webhooks_table = Table(
    "webhooks",
    metadata,
    Column("webhook_id", String, primary_key=True),
    Column("name", String, nullable=False),
    Column("url", String, nullable=False),
    Column("events_json", JsonType(), nullable=False),
    Column("secret", String, nullable=False),  # Fernet-encrypted (SecretBox)
    Column("enabled", Boolean, nullable=False, default=True),
    Column("consecutive_failures", Integer, nullable=False, default=0),
    Column("disabled_reason", String),
    Column("created_at", UTCDateTime(), nullable=False),
    Column("updated_at", UTCDateTime(), nullable=False),
    Column("created_by", String, nullable=False),
)

webhook_deliveries_table = Table(
    "webhook_deliveries",
    metadata,
    Column("delivery_id", String, primary_key=True),
    Column("webhook_id", String, nullable=False, index=True),
    Column("event", String, nullable=False),
    Column("event_id", String, nullable=False),
    Column("payload_json", JsonType(), nullable=False),
    Column("status", String, nullable=False, index=True),  # pending | delivering | delivered | failed
    Column("attempts", Integer, nullable=False, default=0),
    Column("next_attempt_at", UTCDateTime(), nullable=False, index=True),
    Column("lease_until", UTCDateTime()),
    Column("last_attempt_at", UTCDateTime()),
    Column("last_status_code", Integer),
    Column("last_error", String),
    Column("dedupe_key", String),
    Column("created_at", UTCDateTime(), nullable=False),
    Column("delivered_at", UTCDateTime()),
    Index("ix_webhook_deliveries_dedupe", "webhook_id", "dedupe_key", unique=True),
)

# Operator settings: small named values, e.g. which contact is the operator.
operator_settings_table = Table(
    "operator_settings",
    metadata,
    Column("name", String, primary_key=True),
    Column("value_json", JsonType()),
    Column("updated_at", UTCDateTime(), nullable=False),
)

# Child tables keyed by contact_id that are rewritten on every contact upsert.
CONTACT_CHILD_TABLES = (source_records_table, raw_fields_table, media_table, conflicts_table, tombstones_table, identifiers_table)
