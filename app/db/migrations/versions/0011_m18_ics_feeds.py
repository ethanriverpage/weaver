"""ICS feed credentials (`kind="ics_feed"`) can be limited to one tag (`credentials.feed_tag`).

Revision ID: 0011_m18_ics_feeds
Revises: 0010_shared_identifiers
Create Date: 2026-12-21
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0011_m18_ics_feeds"
down_revision = "0010_shared_identifiers"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("credentials") as batch:
        batch.add_column(sa.Column("feed_tag", sa.String(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("credentials") as batch:
        batch.drop_column("feed_tag")
