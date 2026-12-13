"""Add mapfile_status_char to rescue_runs.

The status character from the ddrescue mapfile status line
(?, *, /, -, +) so the UI can display the current operation
(Copying, Trimming, Scraping, Retrying, Finished) rather than
just the pass number.

Revision ID: 0058_rescue_status_char
Revises: 0053_rescue_prog_v2
Create Date: 2026-12-13
"""
from typing import Union

import sqlalchemy as sa
from alembic import op

revision: str = "0058_rescue_status_char"
down_revision: Union[str, None] = "0053_rescue_prog_v2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "rescue_runs",
        sa.Column("mapfile_status_char", sa.String(2), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("rescue_runs", "mapfile_status_char")
