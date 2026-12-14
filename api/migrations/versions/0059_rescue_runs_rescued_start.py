"""Add rescued_bytes_start to rescue_runs.

Stores the mapfile rescued_bytes at the START of a ddrescue run so the UI
can display "recovered this run = mapfile_rescued_bytes - rescued_bytes_start"
both in the progress panel and in the per-drive history pills.

Revision ID: 0059_rescue_runs_rescued_start
Revises: 0058_rescue_status_char
Create Date: 2026-12-14
"""
from typing import Union

import sqlalchemy as sa
from alembic import op

revision: str = "0059_rescue_runs_rescued_start"
down_revision: Union[str, None] = "0058_rescue_status_char"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "rescue_runs",
        sa.Column("rescued_bytes_start", sa.BigInteger(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("rescue_runs", "rescued_bytes_start")
