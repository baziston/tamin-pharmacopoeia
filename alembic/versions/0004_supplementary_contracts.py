"""افزودن قرارداد بیمهٔ تکمیلی و اتصال آن به نسخه

Revision ID: 0004_supplementary_contracts
Revises: 0003_prescription_rules
Create Date: 2026-12-27
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0004_supplementary_contracts"
down_revision = "0003_prescription_rules"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "supplementary_contract",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("insurer", sa.String(length=100), nullable=False),
        sa.Column("coverage_cap_rial", sa.Integer(), nullable=False),
        sa.Column("franchise_percent", sa.Numeric(precision=5, scale=2),
                  server_default="0", nullable=False),
        sa.Column("excluded_drug_codes", sa.Text(), nullable=False),
        sa.Column("created_at", sa.String(), nullable=False),
        sa.Column("updated_at", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )

    with op.batch_alter_table("prescription") as batch:
        batch.add_column(sa.Column("supplementary_contract_id",
                                   sa.Integer(), nullable=True))
        batch.create_foreign_key(
            "fk_prescription_contract", "supplementary_contract",
            ["supplementary_contract_id"], ["id"], ondelete="SET NULL",
        )


def downgrade() -> None:
    with op.batch_alter_table("prescription") as batch:
        batch.drop_constraint("fk_prescription_contract", type_="foreignkey")
        batch.drop_column("supplementary_contract_id")
    op.drop_table("supplementary_contract")
