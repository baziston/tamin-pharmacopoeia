"""مدل‌های SQLAlchemy فارماکوپه — مطابق schema.sql (SQLite) و مهاجرت Alembic."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Float,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class CrawlRun(Base):
    __tablename__ = "crawl_run"

    run_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    started_at: Mapped[str] = mapped_column(String, nullable=False)
    finished_at: Mapped[str | None] = mapped_column(String)
    source_url: Mapped[str] = mapped_column(String, nullable=False)
    page_last_update: Mapped[str | None] = mapped_column(String)
    reported_rows: Mapped[int | None] = mapped_column(Integer)
    scraped_rows: Mapped[int | None] = mapped_column(Integer, server_default="0")
    rows_seen: Mapped[int | None] = mapped_column(Integer, server_default="0")
    duplicate_rows: Mapped[int | None] = mapped_column(Integer, server_default="0")
    conflict_rows: Mapped[int | None] = mapped_column(Integer, server_default="0")
    status: Mapped[str | None] = mapped_column(String, server_default="running")
    note: Mapped[str | None] = mapped_column(String)


class Drug(Base):
    __tablename__ = "drug"

    code: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    name_norm: Mapped[str | None] = mapped_column(String)
    shape: Mapped[str | None] = mapped_column(String)
    insured: Mapped[str | None] = mapped_column(String)
    hospital_only: Mapped[int | None] = mapped_column(Integer)
    office_presence: Mapped[int | None] = mapped_column(Integer)
    dossier_required: Mapped[int | None] = mapped_column(Integer)
    prescribe_cap: Mapped[str | None] = mapped_column(String)
    prescribe_cap_num: Mapped[float | None] = mapped_column(Float)
    special_disease: Mapped[int | None] = mapped_column(Integer)
    barcode_required: Mapped[int | None] = mapped_column(Integer)
    e_prescription_only: Mapped[int | None] = mapped_column(Integer)
    price_without_subsidy: Mapped[int | None] = mapped_column(Integer)
    org_share_percent: Mapped[float | None] = mapped_column(Float)
    gov_subsidy: Mapped[int | None] = mapped_column(Integer)
    org_accepted_total: Mapped[int | None] = mapped_column(Integer)
    first_seen_run: Mapped[int | None] = mapped_column(
        ForeignKey("crawl_run.run_id", name="fk_drug_first_seen_run")
    )
    last_seen_run: Mapped[int | None] = mapped_column(
        ForeignKey("crawl_run.run_id", name="fk_drug_last_seen_run")
    )
    updated_at: Mapped[str | None] = mapped_column(String)


class DrugSnapshot(Base):
    __tablename__ = "drug_snapshot"

    run_id: Mapped[int] = mapped_column(
        ForeignKey("crawl_run.run_id", ondelete="CASCADE", name="fk_snapshot_run"),
        primary_key=True,
    )
    code: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    insured: Mapped[str | None] = mapped_column(String)
    hospital_only: Mapped[int | None] = mapped_column(Integer)
    office_presence: Mapped[int | None] = mapped_column(Integer)
    dossier_required: Mapped[int | None] = mapped_column(Integer)
    prescribe_cap: Mapped[str | None] = mapped_column(String)
    special_disease: Mapped[int | None] = mapped_column(Integer)
    barcode_required: Mapped[int | None] = mapped_column(Integer)
    e_prescription_only: Mapped[int | None] = mapped_column(Integer)
    price_without_subsidy: Mapped[int | None] = mapped_column(Integer)
    org_share_percent: Mapped[float | None] = mapped_column(Float)
    gov_subsidy: Mapped[int | None] = mapped_column(Integer)
    org_accepted_total: Mapped[int | None] = mapped_column(Integer)


class Specialty(Base):
    __tablename__ = "specialty"

    code: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    name_norm: Mapped[str | None] = mapped_column(String)


class DrugSpecialty(Base):
    __tablename__ = "drug_specialty"
    __table_args__ = (
        CheckConstraint("relation IN ('related','non_related')",
                        name="ck_drug_specialty_relation"),
    )

    drug_code: Mapped[str] = mapped_column(
        ForeignKey("drug.code", ondelete="CASCADE", name="fk_ds_drug"), primary_key=True
    )
    specialty_code: Mapped[str] = mapped_column(
        ForeignKey("specialty.code", ondelete="CASCADE", name="fk_ds_specialty"),
        primary_key=True,
    )
    relation: Mapped[str] = mapped_column(String, primary_key=True)
    status: Mapped[str | None] = mapped_column(String)
    status_date: Mapped[str | None] = mapped_column(String)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("crawl_run.run_id"))


class Codebook(Base):
    __tablename__ = "codebook"

    run_id: Mapped[int] = mapped_column(
        ForeignKey("crawl_run.run_id", ondelete="CASCADE", name="fk_codebook_run"),
        primary_key=True,
    )
    list_name: Mapped[str] = mapped_column(String, primary_key=True)
    value: Mapped[str] = mapped_column(String, primary_key=True)
    label: Mapped[str] = mapped_column(String, nullable=False)


class Prescription(Base):
    """نسخهٔ ثبت‌شده در پذیرش — هنوز از سامانهٔ بیمه دریافت نشده است."""

    __tablename__ = "prescription"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    national_code: Mapped[str] = mapped_column(String(10), nullable=False)
    tracking_code: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default="pending_retrieval"
    )
    created_at: Mapped[str] = mapped_column(String, nullable=False)
    supplementary_contract_id: Mapped[int | None] = mapped_column(
        ForeignKey("supplementary_contract.id", ondelete="SET NULL",
                   name="fk_prescription_contract"),
        nullable=True,
    )
    patient_name: Mapped[str | None] = mapped_column(String(200))
    prescription_date: Mapped[str | None] = mapped_column(String(64))
    doctor_name: Mapped[str | None] = mapped_column(String(200))
    doctor_specialty: Mapped[str | None] = mapped_column(String(200))
    upstream_status: Mapped[str | None] = mapped_column(String(128))
    raw_response: Mapped[str | None] = mapped_column(Text)
    retrieval_message: Mapped[str | None] = mapped_column(Text)
    retrieved_at: Mapped[str | None] = mapped_column(String)


class SupplementaryContract(Base):
    """قرارداد بیمهٔ تکمیلی (Rasa TPA، دی، پارسیان، نفت و ...)."""

    __tablename__ = "supplementary_contract"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    insurer: Mapped[str] = mapped_column(String(100), nullable=False)
    coverage_cap_rial: Mapped[int] = mapped_column(Integer, nullable=False)
    franchise_percent: Mapped[Decimal] = mapped_column(
        Numeric(5, 2), nullable=False, server_default="0"
    )
    excluded_drug_codes: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[str] = mapped_column(String, nullable=False)
    updated_at: Mapped[str] = mapped_column(String, nullable=False)


class PrescriptionItem(Base):
    """یک قلم دارویی نسخه برای بررسی با فارماکوپه و قوانین."""

    __tablename__ = "prescription_item"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    prescription_id: Mapped[int] = mapped_column(
        ForeignKey("prescription.id", ondelete="CASCADE", name="fk_item_prescription"),
        nullable=False,
        index=True,
    )
    drug_code: Mapped[str] = mapped_column(String(64), nullable=False)
    drug_name: Mapped[str | None] = mapped_column(String(500))
    barcode: Mapped[str | None] = mapped_column(String(64))
    quantity: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))
    is_electronic: Mapped[bool | None] = mapped_column(Boolean)
    created_at: Mapped[str] = mapped_column(String, nullable=False)


class PrescriptionItemDecision(Base):
    """تصمیم انسانی ثبت‌شده برای یک قلم نسخه (تاریخچهٔ تصمیم‌ها حفظ می‌شود)."""

    __tablename__ = "prescription_item_decision"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    prescription_item_id: Mapped[int] = mapped_column(
        ForeignKey("prescription_item.id", ondelete="CASCADE",
                   name="fk_decision_item"),
        nullable=False,
        index=True,
    )
    decision: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)
    decided_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("app_user.id", ondelete="SET NULL", name="fk_decision_user"),
        nullable=True,
    )
    decided_by_name: Mapped[str] = mapped_column(String(200), nullable=False)
    decided_by_username: Mapped[str] = mapped_column(String(100), nullable=False)
    decided_at: Mapped[str] = mapped_column(String, nullable=False)


class Rule(Base):
    """قانون نسخه‌بندی‌شده (نسخه‌دار) برای بررسی اقلام نسخه."""

    __tablename__ = "rule"
    __table_args__ = (UniqueConstraint("code", "version", name="uq_rule_code_version"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    check_type: Mapped[str] = mapped_column(String(64), nullable=False)
    source: Mapped[str] = mapped_column(String, nullable=False)
    valid_from: Mapped[str] = mapped_column(String(10), nullable=False)
    valid_until: Mapped[str | None] = mapped_column(String(10))
    condition: Mapped[str] = mapped_column(Text, nullable=False)
    message: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[str] = mapped_column(String, nullable=False)


class AppUser(Base):
    """کاربر سامانه (مسئول فنی یا اپراتور)."""

    __tablename__ = "app_user"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    password_hash: Mapped[str] = mapped_column(String(300), nullable=False)
    full_name: Mapped[str] = mapped_column(String(200), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[str] = mapped_column(String, nullable=False)
    last_login_at: Mapped[str | None] = mapped_column(String)


class UserSession(Base):
    """نشست ورود کاربر؛ توکن خام فقط در کوکی مرورگر است و اینجا هش آن ذخیره می‌شود."""

    __tablename__ = "user_session"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("app_user.id", ondelete="CASCADE", name="fk_user_session_user"),
        nullable=False,
        index=True,
    )
    created_at: Mapped[str] = mapped_column(String, nullable=False)
    expires_at: Mapped[str] = mapped_column(String, nullable=False)
    revoked_at: Mapped[str | None] = mapped_column(String)


class AuditEvent(Base):
    """رویداد امنیتی و ممیزی؛ بدون رمز، کد ملی یا محتوای محرمانه."""

    __tablename__ = "audit_event"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    username: Mapped[str] = mapped_column(String(100), nullable=False)
    user_full_name: Mapped[str | None] = mapped_column(String(200))
    user_role: Mapped[str | None] = mapped_column(String(32))
    description: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(String, nullable=False, index=True)
