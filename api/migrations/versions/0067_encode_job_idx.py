"""Add indexes to encode_jobs for status, profile_id, disc_id, completed_at.

These columns are used in WHERE, JOIN, and ORDER BY clauses on every poll
but had no indexes, causing seq scans + N+1 lazy loads on large tables.

Revision ID: 0067_encode_job_idx
Revises: 0066_physical_drive_model
Create Date: 2026-12-30
"""

revision = "0067_encode_job_idx"
down_revision = "0066_physical_drive_model"
branch_labels = None
depends_on = None

from alembic import op


def upgrade():
    op.create_index("ix_ej_profile_id",   "encode_jobs", ["profile_id"])
    op.create_index("ix_ej_disc_id",      "encode_jobs", ["disc_id"])
    op.create_index("ix_ej_status",       "encode_jobs", ["status"])
    op.create_index("ix_ej_completed_at", "encode_jobs", ["completed_at"])


def downgrade():
    op.drop_index("ix_ej_completed_at", table_name="encode_jobs")
    op.drop_index("ix_ej_status",       table_name="encode_jobs")
    op.drop_index("ix_ej_disc_id",      table_name="encode_jobs")
    op.drop_index("ix_ej_profile_id",   table_name="encode_jobs")
