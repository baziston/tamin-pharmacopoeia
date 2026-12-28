"""افزودن اطلاعات دریافت نسخه از سامانهٔ تأمین اجتماعی

Revision ID: 0005_tamin_retrieval
Revises: 0004_supplementary_contracts
Create Date: 2026-12-28
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0005_tamin_retrieval"
down_revision = "0004_supplementary_contracts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("prescription") as batch:
        batch.add_column(sa.Column("patient_name", sa.String(length=200), nullable=True))
        batch.add_column(sa.Column("prescription_date", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("doctor_name", sa.String(length=200), nullable=True))
        batch.add_column(sa.Column("doctor_specialty", sa.String(length=200), nullable=True))
        batch.add_column(sa.Column("upstream_status", sa.String(length=128), nullable=True))
        batch.add_column(sa.Column("raw_response", sa.Text(), nullable=True))
        batch.add_column(sa.Column("retrieval_message", sa.Text(), nullable=True))
        batch.add_column(sa.Column("retrieved_at", sa.String(), nullable=True))

    with op.batch_alter_table("prescription_item") as batch:
        batch.add_column(sa.Column("drug_name", sa.String(length=500), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("prescription_item") as batch:
        batch.drop_column("drug_name")
    with op.batch_alter_table("prescription") as batch:
        batch.drop_column("retrieved_at")
        batch.drop_column("retrieval_message")
        batch.drop_column("raw_response")
        batch.drop_column("upstream_status")
        batch.drop_column("doctor_specialty")
        batch.drop_column("doctor_name")
        batch.drop_column("prescription_date")
        batch.drop_column("patient_name")
