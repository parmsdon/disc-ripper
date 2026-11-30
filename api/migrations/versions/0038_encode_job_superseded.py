"""encode_jobs: add 'superseded' value to jobstatus enum

Revision ID: 0038_encode_job_superseded
Revises: 0037_rip_jobs_disc_null
Create Date: 2026-11-30

Adds 'superseded' to the jobstatus enum so encode jobs invalidated by a
re-rip can be distinguished from genuine failures.  Row conversion in the
next migration (0039) so the new value is committed before it is used.
"""
from alembic import op

revision = "0038_encode_job_superseded"
down_revision = "0037_rip_jobs_disc_null"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TYPE jobstatus ADD VALUE IF NOT EXISTS 'superseded'")


def downgrade():
    # Postgres does not support removing enum values; leave the type intact.
    pass
