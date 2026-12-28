"""Unique source keys, source record revisions, raw-field attribution.

- `(source, source_record_id)` becomes unique. Databases imported with the pre-M3 importers can
  hold duplicates (every re-import created a new contact). Those are renamed to
  `<id>#dup-<n>` (oldest row keeps the original id) so the constraint can be created without
  losing anything; the duplicate contacts surface as merge candidates through normal matching.
- `source_record_revisions` keeps every distinct raw payload seen for a source record.
- `contact_raw_fields.source` / `.source_record_id` attribute each raw line to its record.

Revision ID: 0004_m3_source_identity
Revises: 0003_m1_auth
Create Date: 2026-12-18
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

from app.db.tables import UTCDateTime

revision = "0004_m3_source_identity"
down_revision = "0003_m1_auth"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    duplicates = bind.execute(
        sa.text("SELECT source, source_record_id FROM contact_source_records GROUP BY source, source_record_id HAVING COUNT(*) > 1")
    ).all()
    for source, record_id in duplicates:
        ids = bind.execute(
            sa.text("SELECT id FROM contact_source_records WHERE source = :s AND source_record_id = :r ORDER BY id"),
            {"s": source, "r": record_id},
        ).scalars().all()
        for n, row_id in enumerate(ids[1:], start=1):
            bind.execute(sa.text("UPDATE contact_source_records SET source_record_id = :new WHERE id = :id"), {"new": f"{record_id}#dup-{n}", "id": row_id})

    op.drop_index("ix_contact_source_records_source_key", table_name="contact_source_records")
    op.create_index("ix_contact_source_records_source_key", "contact_source_records", ["source", "source_record_id"], unique=True)

    with op.batch_alter_table("contact_raw_fields") as batch:
        batch.add_column(sa.Column("source", sa.String()))
        batch.add_column(sa.Column("source_record_id", sa.String()))
    # Pre-M3 contacts had exactly one source record per import, so attribute their raw lines to it.
    bind.execute(
        sa.text(
            "UPDATE contact_raw_fields SET source = (SELECT s.source FROM contact_source_records s WHERE s.contact_id = contact_raw_fields.contact_id ORDER BY s.id LIMIT 1), "
            "source_record_id = (SELECT s.source_record_id FROM contact_source_records s WHERE s.contact_id = contact_raw_fields.contact_id ORDER BY s.id LIMIT 1)"
        )
    )

    revisions = op.create_table(
        "source_record_revisions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("source_record_id", sa.String(), nullable=False),
        sa.Column("content_hash", sa.String(), nullable=False),
        sa.Column("raw_payload", sa.String(), nullable=False),
        sa.Column("first_seen_at", UTCDateTime(), nullable=False),
        sa.Column("last_seen_at", UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_source_record_revisions"),
    )
    op.create_index("ix_source_record_revisions_key_hash", "source_record_revisions", ["source", "source_record_id", "content_hash"], unique=True)
    rows = bind.execute(sa.text("SELECT source, source_record_id, raw_payload, imported_at FROM contact_source_records")).all()
    seen = set()
    batch_rows = []
    for source, record_id, payload, imported_at in rows:
        if isinstance(imported_at, str):  # raw SQL on SQLite returns text
            imported_at = datetime.fromisoformat(imported_at)
        if imported_at.tzinfo is None:
            imported_at = imported_at.replace(tzinfo=UTC)
        content_hash = hashlib.sha256(payload.encode()).hexdigest()
        if (source, record_id, content_hash) in seen:
            continue
        seen.add((source, record_id, content_hash))
        batch_rows.append({"source": source, "source_record_id": record_id, "content_hash": content_hash, "raw_payload": payload, "first_seen_at": imported_at, "last_seen_at": imported_at})
    if batch_rows:
        op.bulk_insert(revisions, batch_rows)


def downgrade() -> None:
    op.drop_table("source_record_revisions")
    with op.batch_alter_table("contact_raw_fields") as batch:
        batch.drop_column("source_record_id")
        batch.drop_column("source")
    op.drop_index("ix_contact_source_records_source_key", table_name="contact_source_records")
    op.create_index("ix_contact_source_records_source_key", "contact_source_records", ["source", "source_record_id"])
