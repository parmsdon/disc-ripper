"""Add log_total_bytes, mapfile_untried_bytes, mapfile_rescued_at to rescue_runs.

Revision ID: 0053_rescue_prog_v2
Revises: 0052_rescue_progress_lost_bytes
Create Date: 2026-12-07
"""
from typing import Union

import sqlalchemy as sa
from alembic import op

revision: str = "0053_rescue_prog_v2"
down_revision: Union[str, None] = "0052_rescue_progress_lost_bytes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("rescue_runs", sa.Column("log_total_bytes",       sa.BigInteger(), nullable=True))
    op.add_column("rescue_runs", sa.Column("mapfile_untried_bytes", sa.BigInteger(), nullable=True))
    op.add_column("rescue_runs", sa.Column("mapfile_rescued_at",    sa.DateTime(),   nullable=True))


def downgrade() -> None:
    op.drop_column("rescue_runs", "mapfile_rescued_at")
    op.drop_column("rescue_runs", "mapfile_untried_bytes")
    op.drop_column("rescue_runs", "log_total_bytes")
