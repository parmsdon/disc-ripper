"""Add rescue_files table and target_folder to rescue_runs.

rescue_files tracks per-disc rescue folder state for the DVD Catalogue.
target_folder on rescue_runs supports the delete-disc clear_files flow
where the disc row is gone before the worker executes the run.

Revision ID: 0061_rescue_files
Revises: 0060_collection_number_uniq
Create Date: 2026-12-15
"""
from typing import Union

import sqlalchemy as sa
from alembic import op

revision: str = "0061_rescue_files"
down_revision: Union[str, None] = "0060_collection_number_uniq"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "rescue_files",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("disc_id", sa.Integer(), nullable=True),
        sa.Column("env", sa.String(), nullable=False),
        sa.Column("folder", sa.String(), nullable=False),
        sa.Column("image_bytes", sa.BigInteger(), nullable=True),
        sa.Column("total_bytes", sa.BigInteger(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["disc_id"], ["discs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("disc_id"),
        sa.UniqueConstraint("env", "folder", name="uq_rescue_files_env_folder"),
    )
    op.add_column(
        "rescue_runs",
        sa.Column("target_folder", sa.String(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("rescue_runs", "target_folder")
    op.drop_table("rescue_files")
