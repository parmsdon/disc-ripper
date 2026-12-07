"""add rescue_runs table

Revision ID: 0046_rescue_runs
Revises: fea31f65dd61
Create Date: 2026-12-07 00:00:00.000000

Creates the rescue_runs table in all environments.  Rescue API endpoints
refuse (403) in prod, so the table remains empty there in normal operation.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0046_rescue_runs"
down_revision: Union[str, None] = "0040_rip_job_progress_updated_at"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "rescue_runs",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "disc_id",
            sa.Integer,
            sa.ForeignKey("discs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("drive_label", sa.String, nullable=True),
        sa.Column("action", sa.String, nullable=False),
        sa.Column("status", sa.String, nullable=False, server_default="pending"),
        sa.Column("started_at", sa.DateTime, nullable=True),
        sa.Column("completed_at", sa.DateTime, nullable=True),
        sa.Column("log", sa.Text, nullable=True, server_default=""),
        sa.Column("cancel_requested", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("iso_path", sa.String, nullable=True),
        sa.Column("fingerprint_mismatch", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("env", sa.String, nullable=False, server_default="dev"),
        sa.Column("created_at", sa.DateTime, nullable=False),
    )
    op.create_index("ix_rescue_runs_status", "rescue_runs", ["status"])
    op.create_index("ix_rescue_runs_disc_id", "rescue_runs", ["disc_id"])


def downgrade() -> None:
    op.drop_index("ix_rescue_runs_disc_id", table_name="rescue_runs")
    op.drop_index("ix_rescue_runs_status", table_name="rescue_runs")
    op.drop_table("rescue_runs")
