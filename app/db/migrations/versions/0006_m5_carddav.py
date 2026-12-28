"""CardDAV change counter, tag-filtered address books, per-device vCard profile.

- `contacts.sync_seq` + `sync_state`: a global change counter for RFC 6578 sync-collection.
  Existing contacts are numbered in creation order.
- `address_books`: optional extra address books, each limited to one tag.
- `credentials.carddav_profile`: pin an app password (device) to the Apple or generic vCard profile.

Revision ID: 0006_m5_carddav
Revises: 0005_m7_jobs_and_merge
Create Date: 2026-12-18
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from app.db.tables import UTCDateTime

revision = "0006_m5_carddav"
down_revision = "0005_m7_jobs_and_merge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("contacts") as batch:
        batch.add_column(sa.Column("sync_seq", sa.Integer(), nullable=False, server_default="0"))
    op.create_index("ix_contacts_sync_seq", "contacts", ["sync_seq"])
    op.create_table(
        "sync_state",
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("value", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("name", name="pk_sync_state"),
    )
    bind = op.get_bind()
    ids = bind.execute(sa.text("SELECT contact_id FROM contacts ORDER BY created_at, contact_id")).scalars().all()
    for seq, contact_id in enumerate(ids, start=1):
        bind.execute(sa.text("UPDATE contacts SET sync_seq = :seq WHERE contact_id = :id"), {"seq": seq, "id": contact_id})
    bind.execute(sa.text("INSERT INTO sync_state (name, value) VALUES ('contacts', :v)"), {"v": len(ids)})

    op.create_table(
        "address_books",
        sa.Column("book_id", sa.String(), nullable=False),
        sa.Column("display_name", sa.String(), nullable=False),
        sa.Column("tag", sa.String()),
        sa.Column("description", sa.String()),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("book_id", name="pk_address_books"),
    )
    with op.batch_alter_table("credentials") as batch:
        batch.add_column(sa.Column("carddav_profile", sa.String()))


def downgrade() -> None:
    with op.batch_alter_table("credentials") as batch:
        batch.drop_column("carddav_profile")
    op.drop_table("address_books")
    op.drop_table("sync_state")
    op.drop_index("ix_contacts_sync_seq", table_name="contacts")
    with op.batch_alter_table("contacts") as batch:
        batch.drop_column("sync_seq")
