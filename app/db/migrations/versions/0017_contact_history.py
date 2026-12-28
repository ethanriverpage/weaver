"""Contact history: every version of every contact, and the photos they had.

Revision ID: 0017_contact_history
Revises: 0016_m26_archive_and_settings
Create Date: 2026-12-24
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from app.db.tables import JsonType, UTCDateTime

revision = "0017_contact_history"
down_revision = "0016_m26_archive_and_settings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "contact_versions",
        sa.Column("version_id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("contact_id", sa.String(), nullable=False),
        sa.Column("recorded_at", UTCDateTime(), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("origin", sa.String(), nullable=False),
        sa.Column("actor", sa.String(), nullable=True),
        sa.Column("source", sa.String(), nullable=True),
        sa.Column("sync_run_id", sa.String(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("snapshot_json", JsonType(), nullable=False),
        sa.PrimaryKeyConstraint("version_id", name="pk_contact_versions"),
    )
    op.create_index("ix_contact_versions_contact_id", "contact_versions", ["contact_id"])
    op.create_index("ix_contact_versions_sync_run_id", "contact_versions", ["sync_run_id"])
    op.create_table(
        "contact_version_photos",
        sa.Column("photo_hash", sa.String(), nullable=False),
        sa.Column("payload_json", JsonType(), nullable=False),
        sa.PrimaryKeyConstraint("photo_hash", name="pk_contact_version_photos"),
    )


def downgrade() -> None:
    op.drop_table("contact_version_photos")
    op.drop_index("ix_contact_versions_sync_run_id", table_name="contact_versions")
    op.drop_index("ix_contact_versions_contact_id", table_name="contact_versions")
    op.drop_table("contact_versions")
