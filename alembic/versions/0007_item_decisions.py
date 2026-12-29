"""افزودن جدول تصمیم‌های انسانی اقلام نسخه

Revision ID: 0007_item_decisions
Revises: 0006_users_sessions
Create Date: 2026-12-29
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0007_item_decisions"
down_revision = "0006_users_sessions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "prescription_item_decision",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("prescription_item_id", sa.Integer(), nullable=False),
        sa.Column("decision", sa.String(length=16), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("decided_by_user_id", sa.Integer(), nullable=True),
        sa.Column("decided_by_name", sa.String(length=200), nullable=False),
        sa.Column("decided_by_username", sa.String(length=100), nullable=False),
        sa.Column("decided_at", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(
            ["prescription_item_id"], ["prescription_item.id"],
            name="fk_decision_item", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["decided_by_user_id"], ["app_user.id"],
            name="fk_decision_user", ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_prescription_item_decision_prescription_item_id",
                    "prescription_item_decision", ["prescription_item_id"])


def downgrade() -> None:
    op.drop_index("ix_prescription_item_decision_prescription_item_id",
                  table_name="prescription_item_decision")
    op.drop_table("prescription_item_decision")
