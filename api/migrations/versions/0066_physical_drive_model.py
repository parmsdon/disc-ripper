"""Add drive_model to physical_drives for display in drive cards.

Stores the hardware vendor + model string read from /sys/block/srN/device/
vendor and model at ripper startup, so the UI can show e.g.
"Drive 2 (ASUS DRW-24D5MT)".
"""

import sqlalchemy as sa
from alembic import op

revision = "0066_physical_drive_model"
down_revision = "0065_rescue_run_vts_extents"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "physical_drives",
        sa.Column("drive_model", sa.String(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("physical_drives", "drive_model")
