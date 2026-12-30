"""افزودن ستون بارکد اصالت به اقلام نسخه

Revision ID: 0009_item_barcode
Revises: 0008_audit_events
Create Date: 2026-12-30
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0009_item_barcode"
down_revision = "0008_audit_events"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("prescription_item") as batch:
        batch.add_column(sa.Column("barcode", sa.String(length=64), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("prescription_item") as batch:
        batch.drop_column("barcode")
