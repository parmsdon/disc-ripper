"""Add unreadable_bytes to rip_jobs; ddrescue progress columns to rescue_runs.

Revision ID: 0052_rescue_progress_lost_bytes
Revises: 57580624a100
Create Date: 2026-12-07
"""

from typing import Union
import sqlalchemy as sa
from alembic import op

revision: str = "0052_rescue_progress_lost_bytes"
down_revision: Union[str, None] = "57580624a100"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("rip_jobs", sa.Column("unreadable_bytes", sa.BigInteger(), nullable=True))

    op.add_column("rescue_runs", sa.Column("ddrescue_unreadable_bytes", sa.BigInteger(), nullable=True))
    op.add_column("rescue_runs", sa.Column("mapfile_total_bytes",   sa.BigInteger(), nullable=True))
    op.add_column("rescue_runs", sa.Column("mapfile_rescued_bytes", sa.BigInteger(), nullable=True))
    op.add_column("rescue_runs", sa.Column("mapfile_bad_bytes",     sa.BigInteger(), nullable=True))
    op.add_column("rescue_runs", sa.Column("mapfile_phase",         sa.String(20),   nullable=True))
    op.add_column("rescue_runs", sa.Column("mapfile_updated_at",    sa.DateTime(),   nullable=True))


def downgrade() -> None:
    op.drop_column("rescue_runs", "mapfile_updated_at")
    op.drop_column("rescue_runs", "mapfile_phase")
    op.drop_column("rescue_runs", "mapfile_bad_bytes")
    op.drop_column("rescue_runs", "mapfile_rescued_bytes")
    op.drop_column("rescue_runs", "mapfile_total_bytes")
    op.drop_column("rescue_runs", "ddrescue_unreadable_bytes")
    op.drop_column("rip_jobs", "unreadable_bytes")
