"""rescue_runs_output_bytes

Revision ID: 57580624a100
Revises: 0046_rescue_runs
Create Date: 2026-12-07 17:31:11.889942

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '57580624a100'
down_revision: Union[str, None] = '0046_rescue_runs'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('rescue_runs', sa.Column('output_bytes', sa.BigInteger(), nullable=True))


def downgrade() -> None:
    op.drop_column('rescue_runs', 'output_bytes')
