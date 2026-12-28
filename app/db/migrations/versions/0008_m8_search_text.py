"""M8: `contacts.search_text`, so search covers every identifier (names, organization, emails,
phones, addresses, URLs, handles, tags, relationships, notes). Backfilled from the canonical JSON.

Revision ID: 0008_m8_search_text
Revises: 0007_m6_graph_sync
Create Date: 2026-12-18
"""

from __future__ import annotations

import json

import sqlalchemy as sa
from alembic import op

from app.core.identifiers import search_text
from app.db.tables import JsonType

revision = "0008_m8_search_text"
down_revision = "0007_m6_graph_sync"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("contacts") as batch:
        batch.add_column(sa.Column("search_text", sa.Text(), nullable=False, server_default=""))
    contacts = sa.table("contacts", sa.column("contact_id", sa.String), sa.column("canonical_json", JsonType()), sa.column("search_text", sa.Text))
    bind = op.get_bind()
    for contact_id, payload in bind.execute(sa.select(contacts.c.contact_id, contacts.c.canonical_json)).all():
        if isinstance(payload, str):
            payload = json.loads(payload)
        bind.execute(sa.update(contacts).where(contacts.c.contact_id == contact_id).values(search_text=search_text(payload or {})))


def downgrade() -> None:
    with op.batch_alter_table("contacts") as batch:
        batch.drop_column("search_text")
