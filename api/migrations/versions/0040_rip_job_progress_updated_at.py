"""rip_jobs: add progress_updated_at timestamp

Revision ID: 0040_rip_job_progress_updated_at
Revises: 0039_convert_rerip_superseded
Create Date: 2026-11-30

Tracks when progress was last written so the Audit page can distinguish
a job that is actively making progress from one that is genuinely stuck.
"""
from alembic import op
import sqlalchemy as sa

revision = "0040_rip_job_progress_updated_at"
down_revision = "0039_convert_rerip_superseded"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("rip_jobs", sa.Column("progress_updated_at", sa.DateTime(), nullable=True))


def downgrade():
    op.drop_column("rip_jobs", "progress_updated_at")
