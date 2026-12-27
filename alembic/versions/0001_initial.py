"""ساختار اولیهٔ فارماکوپه — همهٔ جدول‌های schema.sql

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-27
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "crawl_run",
        sa.Column("run_id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("started_at", sa.String(), nullable=False),
        sa.Column("finished_at", sa.String(), nullable=True),
        sa.Column("source_url", sa.String(), nullable=False),
        sa.Column("page_last_update", sa.String(), nullable=True),
        sa.Column("reported_rows", sa.Integer(), nullable=True),
        sa.Column("scraped_rows", sa.Integer(), server_default="0", nullable=True),
        sa.Column("rows_seen", sa.Integer(), server_default="0", nullable=True),
        sa.Column("duplicate_rows", sa.Integer(), server_default="0", nullable=True),
        sa.Column("conflict_rows", sa.Integer(), server_default="0", nullable=True),
        sa.Column("status", sa.String(), server_default="running", nullable=True),
        sa.Column("note", sa.String(), nullable=True),
        sa.PrimaryKeyConstraint("run_id"),
    )

    op.create_table(
        "drug",
        sa.Column("code", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("name_norm", sa.String(), nullable=True),
        sa.Column("shape", sa.String(), nullable=True),
        sa.Column("insured", sa.String(), nullable=True),
        sa.Column("hospital_only", sa.Integer(), nullable=True),
        sa.Column("office_presence", sa.Integer(), nullable=True),
        sa.Column("dossier_required", sa.Integer(), nullable=True),
        sa.Column("prescribe_cap", sa.String(), nullable=True),
        sa.Column("prescribe_cap_num", sa.Float(), nullable=True),
        sa.Column("special_disease", sa.Integer(), nullable=True),
        sa.Column("barcode_required", sa.Integer(), nullable=True),
        sa.Column("e_prescription_only", sa.Integer(), nullable=True),
        sa.Column("price_without_subsidy", sa.Integer(), nullable=True),
        sa.Column("org_share_percent", sa.Float(), nullable=True),
        sa.Column("gov_subsidy", sa.Integer(), nullable=True),
        sa.Column("org_accepted_total", sa.Integer(), nullable=True),
        sa.Column("first_seen_run", sa.Integer(), nullable=True),
        sa.Column("last_seen_run", sa.Integer(), nullable=True),
        sa.Column("updated_at", sa.String(), nullable=True),
        sa.ForeignKeyConstraint(["first_seen_run"], ["crawl_run.run_id"],
                                name="fk_drug_first_seen_run"),
        sa.ForeignKeyConstraint(["last_seen_run"], ["crawl_run.run_id"],
                                name="fk_drug_last_seen_run"),
        sa.PrimaryKeyConstraint("code"),
    )
    op.create_index("idx_drug_name", "drug", ["name_norm"])
    op.create_index("idx_drug_shape", "drug", ["shape"])

    op.create_table(
        "specialty",
        sa.Column("code", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("name_norm", sa.String(), nullable=True),
        sa.PrimaryKeyConstraint("code"),
    )

    op.create_table(
        "drug_snapshot",
        sa.Column("run_id", sa.Integer(), nullable=False),
        sa.Column("code", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("insured", sa.String(), nullable=True),
        sa.Column("hospital_only", sa.Integer(), nullable=True),
        sa.Column("office_presence", sa.Integer(), nullable=True),
        sa.Column("dossier_required", sa.Integer(), nullable=True),
        sa.Column("prescribe_cap", sa.String(), nullable=True),
        sa.Column("special_disease", sa.Integer(), nullable=True),
        sa.Column("barcode_required", sa.Integer(), nullable=True),
        sa.Column("e_prescription_only", sa.Integer(), nullable=True),
        sa.Column("price_without_subsidy", sa.Integer(), nullable=True),
        sa.Column("org_share_percent", sa.Float(), nullable=True),
        sa.Column("gov_subsidy", sa.Integer(), nullable=True),
        sa.Column("org_accepted_total", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(["run_id"], ["crawl_run.run_id"],
                                ondelete="CASCADE", name="fk_snapshot_run"),
        sa.PrimaryKeyConstraint("run_id", "code"),
    )

    op.create_table(
        "drug_specialty",
        sa.Column("drug_code", sa.String(), nullable=False),
        sa.Column("specialty_code", sa.String(), nullable=False),
        sa.Column("relation", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=True),
        sa.Column("status_date", sa.String(), nullable=True),
        sa.Column("run_id", sa.Integer(), nullable=True),
        sa.CheckConstraint("relation IN ('related','non_related')",
                           name="ck_drug_specialty_relation"),
        sa.ForeignKeyConstraint(["drug_code"], ["drug.code"],
                                ondelete="CASCADE", name="fk_ds_drug"),
        sa.ForeignKeyConstraint(["specialty_code"], ["specialty.code"],
                                ondelete="CASCADE", name="fk_ds_specialty"),
        sa.ForeignKeyConstraint(["run_id"], ["crawl_run.run_id"]),
        sa.PrimaryKeyConstraint("drug_code", "specialty_code", "relation"),
    )
    op.create_index("idx_ds_spec", "drug_specialty", ["specialty_code", "relation"])

    op.create_table(
        "codebook",
        sa.Column("run_id", sa.Integer(), nullable=False),
        sa.Column("list_name", sa.String(), nullable=False),
        sa.Column("value", sa.String(), nullable=False),
        sa.Column("label", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["crawl_run.run_id"],
                                ondelete="CASCADE", name="fk_codebook_run"),
        sa.PrimaryKeyConstraint("run_id", "list_name", "value"),
    )


def downgrade() -> None:
    op.drop_table("codebook")
    op.drop_index("idx_ds_spec", table_name="drug_specialty")
    op.drop_table("drug_specialty")
    op.drop_table("drug_snapshot")
    op.drop_table("specialty")
    op.drop_index("idx_drug_shape", table_name="drug")
    op.drop_index("idx_drug_name", table_name="drug")
    op.drop_table("drug")
    op.drop_table("crawl_run")
