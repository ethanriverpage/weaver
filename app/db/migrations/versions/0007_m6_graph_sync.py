"""Microsoft Graph sync state.

- `sync_jobs.state_json`: what a runner carries between runs (the Graph deltaLink).
- `oauth_flows`: Microsoft sign-ins in progress (auth-code + PKCE), each used once.
- Microsoft jobs lose the pre-M6 config keys (`contacts`, `tenant_id`, `user_id`, `cursor`); a job
  without an `account_id` is disabled, since it now needs a connected mailbox.

Revision ID: 0007_m6_graph_sync
Revises: 0006_m5_carddav
Create Date: 2026-12-18
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from app.db.tables import JsonType, UTCDateTime

revision = "0007_m6_graph_sync"
down_revision = "0006_m5_carddav"
branch_labels = None
depends_on = None

LEGACY_KEYS = ("contacts", "tenant_id", "user_id", "cursor")


def upgrade() -> None:
    with op.batch_alter_table("sync_jobs") as batch:
        batch.add_column(sa.Column("state_json", JsonType(), nullable=False, server_default="{}"))
    op.create_table(
        "oauth_flows",
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("provider", sa.String(), nullable=False),
        sa.Column("code_verifier", sa.String(), nullable=False),
        sa.Column("data_json", JsonType(), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("state", name="pk_oauth_flows"),
    )

    jobs = sa.table("sync_jobs", sa.column("job_id", sa.String), sa.column("source_system", sa.String), sa.column("config_json", JsonType()), sa.column("enabled", sa.Integer), sa.column("next_run_at", UTCDateTime()), sa.column("last_error", sa.String))
    bind = op.get_bind()
    for job_id, config in bind.execute(sa.select(jobs.c.job_id, jobs.c.config_json).where(jobs.c.source_system == "microsoft_365")).all():
        config = {k: v for k, v in (config or {}).items() if k not in LEGACY_KEYS}
        values: dict = {"config_json": config}
        if not config.get("account_id"):
            values.update(enabled=0, next_run_at=None, last_error="Disabled by the M6 upgrade: connect a Microsoft mailbox and set account_id")
        bind.execute(sa.update(jobs).where(jobs.c.job_id == job_id).values(**values))


def downgrade() -> None:
    op.drop_table("oauth_flows")
    with op.batch_alter_table("sync_jobs") as batch:
        batch.drop_column("state_json")
