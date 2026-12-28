"""Archived contacts (`contacts.archived_at`) and operator settings.

Revision ID: 0016_m26_archive_and_settings
Revises: 0015_m23_webhooks
Create Date: 2026-12-21
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from app.db.tables import JsonType, UTCDateTime

revision = "0016_m26_archive_and_settings"
down_revision = "0015_m23_webhooks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("contacts") as batch:
        batch.add_column(sa.Column("archived_at", UTCDateTime(), nullable=True))
    op.create_table(
        "operator_settings",
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("value_json", JsonType(), nullable=True),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("name", name="pk_operator_settings"),
    )


def downgrade() -> None:
    op.drop_table("operator_settings")
    with op.batch_alter_table("contacts") as batch:
        batch.drop_column("archived_at")
