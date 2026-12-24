"""Add vts_extents_json to rescue_runs for live main-title figure.

Caches the parsed main-title VOB extents (from isoinfo) on the rescue run
row so the rescue worker can intersect them with the live mapfile on each
progress update without re-running isoinfo.

Revision ID: 0065_rescue_run_vts_extents
Revises: 0064_installed_rip_job_id
Create Date: 2026-12-24
"""
import sqlalchemy as sa
from alembic import op

revision = "0065_rescue_run_vts_extents"
down_revision = "0064_installed_rip_job_id"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("rescue_runs",
        sa.Column("vts_extents_json", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("rescue_runs", "vts_extents_json")
