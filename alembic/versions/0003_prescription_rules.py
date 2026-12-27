"""افزودن جدول‌های قوانین نسخه‌بندی‌شده و اقلام نسخه

Revision ID: 0003_prescription_rules
Revises: 0002_prescription
Create Date: 2026-12-27
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0003_prescription_rules"
down_revision = "0002_prescription"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "prescription_item",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("prescription_id", sa.Integer(), nullable=False),
        sa.Column("drug_code", sa.String(length=64), nullable=False),
        sa.Column("quantity", sa.Numeric(precision=12, scale=3), nullable=True),
        sa.Column("is_electronic", sa.Boolean(), nullable=True),
        sa.Column("created_at", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(
            ["prescription_id"], ["prescription.id"],
            name="fk_item_prescription", ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_prescription_item_prescription_id",
                    "prescription_item", ["prescription_id"])

    op.create_table(
        "rule",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("check_type", sa.String(length=64), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("valid_from", sa.String(length=10), nullable=False),
        sa.Column("valid_until", sa.String(length=10), nullable=True),
        sa.Column("condition", sa.Text(), nullable=False),
        sa.Column("message", sa.String(), nullable=False),
        sa.Column("created_at", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("code", "version", name="uq_rule_code_version"),
    )


def downgrade() -> None:
    op.drop_table("rule")
    op.drop_index("ix_prescription_item_prescription_id", table_name="prescription_item")
    op.drop_table("prescription_item")
