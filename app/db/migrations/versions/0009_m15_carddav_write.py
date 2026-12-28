"""Per-device CardDAV write permission (`credentials.carddav_write`, off by default).

Revision ID: 0009_m15_carddav_write
Revises: 0008_m8_search_text
Create Date: 2026-12-19
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0009_m15_carddav_write"
down_revision = "0008_m8_search_text"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("credentials") as batch:
        batch.add_column(sa.Column("carddav_write", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    with op.batch_alter_table("credentials") as batch:
        batch.drop_column("carddav_write")
