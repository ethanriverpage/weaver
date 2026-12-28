"""Shared identifiers: phone numbers and emails that many people have (an office line, an info@
address). They stay on contacts but aren't evidence that two contacts are the same person.

Revision ID: 0010_shared_identifiers
Revises: 0009_m15_carddav_write
Create Date: 2026-12-21
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from app.db.tables import UTCDateTime

revision = "0010_shared_identifiers"
down_revision = "0009_m15_carddav_write"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "shared_identifiers",
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("value", sa.String(), nullable=False),
        sa.Column("note", sa.String(), nullable=True),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("kind", "value", name="pk_shared_identifiers"),
    )


def downgrade() -> None:
    op.drop_table("shared_identifiers")
