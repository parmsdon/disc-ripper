"""encode_jobs: convert 'Source replaced by re-rip' error jobs to superseded

Revision ID: 0039_convert_rerip_superseded
Revises: 0038_encode_job_superseded
Create Date: 2026-11-30

Runs in a separate migration from the enum ADD VALUE so the new value is
committed before this UPDATE uses it (Postgres requirement).
"""
from alembic import op
import sqlalchemy as sa

revision = "0039_convert_rerip_superseded"
down_revision = "0038_encode_job_superseded"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(sa.text("""
        UPDATE encode_jobs
           SET status        = 'superseded'::jobstatus,
               error_message = NULL
         WHERE status        = 'error'
           AND error_message = 'Source replaced by re-rip'
    """))


def downgrade():
    op.execute(sa.text("""
        UPDATE encode_jobs
           SET status        = 'error'::jobstatus,
               error_message = 'Source replaced by re-rip'
         WHERE status = 'superseded'
    """))
