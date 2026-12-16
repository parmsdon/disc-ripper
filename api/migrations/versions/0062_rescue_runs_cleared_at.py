"""Add cleared_at to rescue_runs.

When rescue files are cleared (via clear_files action or automatic cleanup
after a clean Make ISO & Replace), cleared_at is stamped on all prior runs
for the disc.  Drive pills and unreadable-bytes queries filter to cleared_at
IS NULL; keep-best (_should_replace_rescued) deliberately sees all runs.

Revision ID: 0062_rescue_runs_cleared_at
Revises: 0061_rescue_files
Create Date: 2026-12-16
"""
import sqlalchemy as sa
from alembic import op

revision = "0062_rescue_runs_cleared_at"
down_revision = "0061_rescue_files"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "rescue_runs",
        sa.Column("cleared_at", sa.DateTime(), nullable=True),
    )


def downgrade():
    op.drop_column("rescue_runs", "cleared_at")
