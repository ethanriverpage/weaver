"""Credentials, sessions and auth audit events; drop plaintext operator passwords.

The bootstrap operator account used to keep WEAVER_ADMIN_PASSWORD in plaintext in
`account_configs.secret_value`. That value is cleared here, and the app re-hashes the password
from the environment (argon2id) at startup. Plaintext secrets on integration accounts are
encrypted at startup too, since that needs WEAVER_SECRET_KEY, which migrations don't have.

Revision ID: 0003_m1_auth
Revises: 0002_m2_indexes_identifiers
Create Date: 2026-12-18
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from app.db.tables import JsonType, UTCDateTime

revision = "0003_m1_auth"
down_revision = "0002_m2_indexes_identifiers"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "credentials",
        sa.Column("credential_id", sa.String(), nullable=False),
        sa.Column("account_id", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("label", sa.String(), nullable=False),
        sa.Column("secret_hash", sa.String(), nullable=False),
        sa.Column("scopes_json", JsonType(), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("last_used_at", UTCDateTime()),
        sa.Column("expires_at", UTCDateTime()),
        sa.Column("revoked_at", UTCDateTime()),
        sa.PrimaryKeyConstraint("credential_id", name="pk_credentials"),
    )
    op.create_index("ix_credentials_account_id", "credentials", ["account_id"])

    op.create_table(
        "sessions",
        sa.Column("session_hash", sa.String(), nullable=False),
        sa.Column("account_id", sa.String(), nullable=False),
        sa.Column("csrf_token", sa.String(), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("expires_at", UTCDateTime(), nullable=False),
        sa.Column("last_seen_at", UTCDateTime(), nullable=False),
        sa.Column("ip", sa.String()),
        sa.Column("user_agent", sa.String()),
        sa.PrimaryKeyConstraint("session_hash", name="pk_sessions"),
    )
    op.create_index("ix_sessions_account_id", "sessions", ["account_id"])

    op.create_table(
        "auth_events",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("occurred_at", UTCDateTime(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("username", sa.String()),
        sa.Column("account_id", sa.String()),
        sa.Column("ip", sa.String()),
        sa.Column("detail_json", JsonType(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_auth_events"),
    )
    op.create_index("ix_auth_events_occurred_at", "auth_events", ["occurred_at"])
    op.create_index("ix_auth_events_username", "auth_events", ["username"])

    op.execute(sa.text("UPDATE account_configs SET secret_value = NULL WHERE provider = 'weaver'"))


def downgrade() -> None:
    op.drop_table("auth_events")
    op.drop_table("sessions")
    op.drop_table("credentials")
