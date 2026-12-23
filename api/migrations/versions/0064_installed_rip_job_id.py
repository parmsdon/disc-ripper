"""Add discs.installed_rip_job_id — FK to the RipJob that produced the installed ISO.

Revision ID: 0064_installed_rip_job_id
Revises: 0063_main_title_unreadable
Create Date: 2026-12-23
"""
import sqlalchemy as sa
from alembic import op

revision = "0064_installed_rip_job_id"
down_revision = "0063_main_title_unreadable"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("discs", sa.Column("installed_rip_job_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_discs_installed_rip_job_id",
        "discs", "rip_jobs",
        ["installed_rip_job_id"], ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint("fk_discs_installed_rip_job_id", "discs", type_="foreignkey")
    op.drop_column("discs", "installed_rip_job_id")
