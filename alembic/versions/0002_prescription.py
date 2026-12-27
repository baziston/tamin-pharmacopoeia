"""افزودن جدول prescription برای ثبت نسخه‌های خام

Revision ID: 0002_prescription
Revises: 0001_initial
Create Date: 2026-12-27
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0002_prescription"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "prescription",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("national_code", sa.String(length=10), nullable=False),
        sa.Column("tracking_code", sa.String(length=100), nullable=False),
        sa.Column("status", sa.String(length=32), server_default="pending_retrieval",
                  nullable=False),
        sa.Column("created_at", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    op.drop_table("prescription")
