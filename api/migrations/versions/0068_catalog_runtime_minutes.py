"""add runtime_minutes to catalog

Revision ID: 0068_catalog_runtime_minutes
Revises: 0067_encode_job_idx
Create Date: 2026-12-31 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0068_catalog_runtime_minutes'
down_revision: Union[str, None] = '0067_encode_job_idx'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('catalog', sa.Column('runtime_minutes', sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column('catalog', 'runtime_minutes')
