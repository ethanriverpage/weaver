"""Linked relationships (a relationship on one contact pointing at another contact).

Revision ID: 0014_m22_relationship_links
Revises: 0013_m20_reminders
Create Date: 2026-12-21
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from app.db.tables import UTCDateTime

revision = "0014_m22_relationship_links"
down_revision = "0013_m20_reminders"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "relationship_links",
        sa.Column("link_id", sa.String(), nullable=False),
        sa.Column("contact_id", sa.String(), nullable=False),
        sa.Column("rel_key", sa.String(), nullable=False),
        sa.Column("label", sa.String(), nullable=True),
        sa.Column("value", sa.String(), nullable=False),
        sa.Column("target_id", sa.String(), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("created_by", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("link_id", name="pk_relationship_links"),
    )
    op.create_index("ix_relationship_links_contact_id", "relationship_links", ["contact_id"])
    op.create_index("ix_relationship_links_target_id", "relationship_links", ["target_id"])


def downgrade() -> None:
    op.drop_index("ix_relationship_links_target_id", table_name="relationship_links")
    op.drop_index("ix_relationship_links_contact_id", table_name="relationship_links")
    op.drop_table("relationship_links")
