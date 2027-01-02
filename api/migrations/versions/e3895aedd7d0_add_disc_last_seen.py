"""add_disc_last_seen

Revision ID: e3895aedd7d0
Revises: 0068_catalog_runtime_minutes
Create Date: 2027-01-02 10:49:01.760476

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e3895aedd7d0'
down_revision: Union[str, None] = '0068_catalog_runtime_minutes'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('discs', sa.Column('last_seen_drive_id', sa.Integer(), nullable=True))
    op.add_column('discs', sa.Column('last_seen_at', sa.DateTime(), nullable=True))
    op.create_foreign_key('fk_discs_last_seen_drive_id', 'discs', 'drives', ['last_seen_drive_id'], ['id'])


def downgrade() -> None:
    op.drop_constraint('fk_discs_last_seen_drive_id', 'discs', type_='foreignkey')
    op.drop_column('discs', 'last_seen_at')
    op.drop_column('discs', 'last_seen_drive_id')
