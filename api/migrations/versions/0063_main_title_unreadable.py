"""Add main_title_unreadable_bytes to rescue_runs and rip_jobs.

After each ddrescue run and make_iso_and_replace, the unread bytes that fall
inside the disc's main feature (largest total VOB size title set) are computed
by intersecting the ddrescue mapfile unread extents with VOB extents from isoinfo.

Revision ID: 0063_main_title_unreadable
Revises: 0062_rescue_runs_cleared_at
Create Date: 2026-12-23
"""
import sqlalchemy as sa
from alembic import op

revision = "0063_main_title_unreadable"
down_revision = "0062_rescue_runs_cleared_at"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("rescue_runs",
        sa.Column("main_title_unreadable_bytes", sa.BigInteger(), nullable=True))
    op.add_column("rip_jobs",
        sa.Column("main_title_unreadable_bytes", sa.BigInteger(), nullable=True))


def downgrade() -> None:
    op.drop_column("rescue_runs", "main_title_unreadable_bytes")
    op.drop_column("rip_jobs", "main_title_unreadable_bytes")
