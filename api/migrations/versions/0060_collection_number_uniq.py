"""Add unique index on catalog.collection_number (shelf number).

The sync now upserts by collection_number (shelf) rather than mymovies_id,
so the shelf number must be unique among non-null values.  Partial index
(WHERE collection_number IS NOT NULL) lets manually-created catalogue entries
without a shelf number coexist without violating the constraint.

This migration must be applied AFTER any stale catalogue rows from the Dec 2026
My Movies server cutover have been cleaned up (scripts/remap_catalog_after_cutover.py
--apply).  It will fail clearly with a unique-violation error if duplicates remain,
which is intentional — resolve them before proceeding.

Revision ID: 0060_collection_number_uniq
Revises: 0059_rescue_runs_rescued_start
Create Date: 2026-12-15
"""
from typing import Union

import sqlalchemy as sa
from alembic import op

revision: str = "0060_collection_number_uniq"
down_revision: Union[str, None] = "0059_rescue_runs_rescued_start"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_catalog_collection_number_uniq",
        "catalog",
        ["collection_number"],
        unique=True,
        postgresql_where=sa.text("collection_number IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_catalog_collection_number_uniq", table_name="catalog")
