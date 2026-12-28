"""Baseline: the schema as created by `metadata.create_all` up to M0.

Databases created before Alembic was introduced are stamped at this revision by
`app.db.migrate.ensure_schema` (it detects existing tables without an `alembic_version`) and then
upgraded normally.

Revision ID: 0001_baseline
Revises:
Create Date: 2026-12-18
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from app.db.tables import JsonType, UTCDateTime

revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "contacts",
        sa.Column("contact_id", sa.String(), nullable=False),
        sa.Column("display_name", sa.String()),
        sa.Column("primary_email", sa.String()),
        sa.Column("primary_phone", sa.String()),
        sa.Column("canonical_json", JsonType(), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.Column("imported_at", UTCDateTime(), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("contact_id", name="pk_contacts"),
    )
    op.create_index("ix_contacts_display_name", "contacts", ["display_name"])
    op.create_index("ix_contacts_primary_email", "contacts", ["primary_email"])
    op.create_index("ix_contacts_primary_phone", "contacts", ["primary_phone"])

    op.create_table(
        "contact_source_records",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("contact_id", sa.String(), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("source_record_id", sa.String(), nullable=False),
        sa.Column("raw_payload", sa.String(), nullable=False),
        sa.Column("imported_at", UTCDateTime(), nullable=False),
        sa.Column("etag", sa.String()),
        sa.Column("change_key", sa.String()),
        sa.Column("sync_cursor", sa.String()),
        sa.Column("metadata_json", JsonType(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_contact_source_records"),
    )
    op.create_index("ix_contact_source_records_contact_id", "contact_source_records", ["contact_id"])

    op.create_table(
        "contact_raw_fields",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("contact_id", sa.String(), nullable=False),
        sa.Column("group_name", sa.String()),
        sa.Column("field_name", sa.String(), nullable=False),
        sa.Column("params_json", JsonType(), nullable=False),
        sa.Column("field_value", sa.String(), nullable=False),
        sa.Column("line", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_contact_raw_fields"),
    )
    op.create_index("ix_contact_raw_fields_contact_id", "contact_raw_fields", ["contact_id"])

    op.create_table(
        "contact_media",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("contact_id", sa.String(), nullable=False),
        sa.Column("media_kind", sa.String(), nullable=False),
        sa.Column("payload_json", JsonType(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_contact_media"),
    )
    op.create_index("ix_contact_media_contact_id", "contact_media", ["contact_id"])

    op.create_table(
        "contact_conflicts",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("contact_id", sa.String(), nullable=False),
        sa.Column("conflict_id", sa.String(), nullable=False),
        sa.Column("field_name", sa.String(), nullable=False),
        sa.Column("values_json", JsonType(), nullable=False),
        sa.Column("reason", sa.String(), nullable=False),
        sa.Column("winner_source", sa.String()),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("resolution_note", sa.String()),
        sa.Column("resolved_at", UTCDateTime()),
        sa.Column("resolved_by", sa.String()),
        sa.PrimaryKeyConstraint("id", name="pk_contact_conflicts"),
    )
    op.create_index("ix_contact_conflicts_contact_id", "contact_conflicts", ["contact_id"])

    op.create_table(
        "contact_tombstones",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("contact_id", sa.String(), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("source_record_id", sa.String(), nullable=False),
        sa.Column("source_deleted_at", UTCDateTime(), nullable=False),
        sa.Column("source_deleted_by_sync_run", sa.String()),
        sa.Column("weaver_retention_state", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_contact_tombstones"),
    )
    op.create_index("ix_contact_tombstones_contact_id", "contact_tombstones", ["contact_id"])

    op.create_table(
        "sync_runs",
        sa.Column("sync_run_id", sa.String(), nullable=False),
        sa.Column("source_system", sa.String(), nullable=False),
        sa.Column("direction", sa.String(), nullable=False),
        sa.Column("started_at", UTCDateTime(), nullable=False),
        sa.Column("completed_at", UTCDateTime()),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("cursor", sa.String()),
        sa.Column("delta_token", sa.String()),
        sa.Column("records_seen", sa.Integer(), nullable=False),
        sa.Column("records_created", sa.Integer(), nullable=False),
        sa.Column("records_updated", sa.Integer(), nullable=False),
        sa.Column("records_conflicted", sa.Integer(), nullable=False),
        sa.Column("records_tombstoned", sa.Integer(), nullable=False),
        sa.Column("error_summary", sa.String()),
        sa.Column("config_json", JsonType(), nullable=False),
        sa.PrimaryKeyConstraint("sync_run_id", name="pk_sync_runs"),
    )

    op.create_table(
        "sync_run_items",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("item_id", sa.String(), nullable=False),
        sa.Column("sync_run_id", sa.String(), nullable=False),
        sa.Column("source_record_id", sa.String(), nullable=False),
        sa.Column("contact_id", sa.String()),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("detail_json", JsonType(), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_sync_run_items"),
    )
    op.create_index("ix_sync_run_items_sync_run_id", "sync_run_items", ["sync_run_id"])

    op.create_table(
        "sync_jobs",
        sa.Column("job_id", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("source_system", sa.String(), nullable=False),
        sa.Column("direction", sa.String(), nullable=False),
        sa.Column("enabled", sa.Integer(), nullable=False),
        sa.Column("schedule_minutes", sa.Integer(), nullable=False),
        sa.Column("config_json", JsonType(), nullable=False),
        sa.Column("last_run_at", UTCDateTime()),
        sa.Column("next_run_at", UTCDateTime()),
        sa.Column("locked_at", UTCDateTime()),
        sa.Column("last_error", sa.String()),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("job_id", name="pk_sync_jobs"),
    )

    op.create_table(
        "sync_job_runs",
        sa.Column("job_run_id", sa.String(), nullable=False),
        sa.Column("job_id", sa.String(), nullable=False),
        sa.Column("sync_run_id", sa.String()),
        sa.Column("started_at", UTCDateTime(), nullable=False),
        sa.Column("completed_at", UTCDateTime()),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("trigger", sa.String(), nullable=False),
        sa.Column("records_seen", sa.Integer(), nullable=False),
        sa.Column("records_changed", sa.Integer(), nullable=False),
        sa.Column("error_summary", sa.String()),
        sa.Column("metadata_json", JsonType(), nullable=False),
        sa.PrimaryKeyConstraint("job_run_id", name="pk_sync_job_runs"),
    )
    op.create_index("ix_sync_job_runs_job_id", "sync_job_runs", ["job_id"])

    op.create_table(
        "review_queue_items",
        sa.Column("review_id", sa.String(), nullable=False),
        sa.Column("review_type", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("reason", sa.String(), nullable=False),
        sa.Column("related_contact_ids_json", JsonType(), nullable=False),
        sa.Column("related_conflict_id", sa.String()),
        sa.Column("related_sync_run_id", sa.String()),
        sa.Column("chosen_action", sa.String()),
        sa.Column("actor", sa.String()),
        sa.Column("resolution_note", sa.String()),
        sa.Column("payload_json", JsonType(), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.Column("resolved_at", UTCDateTime()),
        sa.PrimaryKeyConstraint("review_id", name="pk_review_queue_items"),
    )

    op.create_table(
        "tenant_configs",
        sa.Column("tenant_id", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("integrations_json", JsonType(), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", name="pk_tenant_configs"),
    )

    op.create_table(
        "account_configs",
        sa.Column("account_id", sa.String(), nullable=False),
        sa.Column("tenant_id", sa.String(), nullable=False),
        sa.Column("provider", sa.String(), nullable=False),
        sa.Column("username", sa.String(), nullable=False),
        sa.Column("auth_mode", sa.String(), nullable=False),
        sa.Column("secret_ref", sa.String()),
        sa.Column("secret_value", sa.String()),
        sa.Column("scopes_json", JsonType(), nullable=False),
        sa.Column("metadata_json", JsonType(), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("account_id", name="pk_account_configs"),
        sa.UniqueConstraint("username", name="uq_account_configs_username"),
    )
    op.create_index("ix_account_configs_tenant_id", "account_configs", ["tenant_id"])


def downgrade() -> None:
    for table in (
        "account_configs",
        "tenant_configs",
        "review_queue_items",
        "sync_job_runs",
        "sync_jobs",
        "sync_run_items",
        "sync_runs",
        "contact_tombstones",
        "contact_conflicts",
        "contact_media",
        "contact_raw_fields",
        "contact_source_records",
        "contacts",
    ):
        op.drop_table(table)
