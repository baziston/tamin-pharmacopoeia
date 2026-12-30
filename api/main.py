"""سرویس FastAPI فارماکوپهٔ تأمین اجتماعی.

پایگاه داده با SQLAlchemy خوانده می‌شود؛ در docker-compose به PostgreSQL وصل
است (DATABASE_URL) و در نبود آن همان SQLite محلی (data/tamin.db) به کار می‌رود.

اجرا (توسعه):   uvicorn api.main:app --reload
اجرا (Docker):  docker compose up --build  →  http://localhost:8000/docs
"""
from __future__ import annotations

import csv
import io
import json
import os
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
)
from pydantic import BaseModel, Field
from sqlalchemy import case, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from db.models import (
    AppUser,
    AuditEvent,
    CrawlRun,
    Drug,
    DrugSpecialty,
    Prescription,
    PrescriptionItem,
    PrescriptionItemDecision,
    Rule,
    Specialty,
    SupplementaryContract,
)
from db.session import get_session, session_factory
from finance.base_insurance import calculate_base_insurance
from finance.supplementary import (
    calculate_supplementary,
    calculate_without_contract,
)
from rules.engine import (
    CHECK_TITLES,
    HUMAN_REVIEW,
    REJECTED,
    STATUS_LABELS,
    aggregate_status,
    active_rules,
    evaluate_item,
)
from rules.seed import ensure_default_rules
from tamin_adapter.client import retrieve_prescription as fetch_tamin_prescription

from . import audit_service, auth_service, telegram_notifier
from .validation import normalize_digits, validate_barcode, validate_national_code

PRESCRIPTION_FORM = Path(__file__).resolve().parent / "static" / "prescription_new.html"
PRESCRIPTION_DETAIL = (Path(__file__).resolve().parent / "static"
                       / "prescription_detail.html")
PRESCRIPTION_PRINT = (Path(__file__).resolve().parent / "static"
                      / "prescription_print.html")
CONTRACTS_PAGE = Path(__file__).resolve().parent / "static" / "contracts.html"
LOGIN_PAGE = Path(__file__).resolve().parent / "static" / "login.html"
AUTH_BAR_JS = Path(__file__).resolve().parent / "static" / "auth_bar.js"
USERS_PAGE = Path(__file__).resolve().parent / "static" / "users.html"
REPORTS_PAGE = Path(__file__).resolve().parent / "static" / "reports.html"
AUDIT_PAGE = Path(__file__).resolve().parent / "static" / "audit.html"
DASHBOARD_PAGE = Path(__file__).resolve().parent / "static" / "dashboard.html"

PRESCRIPTION_STATUS_LABELS = {
    "pending_retrieval": "در انتظار دریافت",
    "awaiting_manual": "منتظر ورود دستی",
    "needs_session": "نیازمند نشست معتبر",
    "retrieved": "دریافت‌شده",
    "retrieval_failed": "خطای دریافت",
}

# ارقام فارسی/عربی و حرف عربی «ي» برای جست‌وجو یکدست می‌شوند.
_FA_TRANS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩ي", "01234567890123456789ی")


def _norm(text: str) -> str:
    return (text or "").translate(_FA_TRANS).strip()


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    with session_factory()() as session:
        auth_service.ensure_initial_admin(session)
    yield


app = FastAPI(
    title="فارماکوپهٔ تأمین اجتماعی — API",
    description=(
        "سرویس خواندن فارماکوپهٔ دارویی معاونت درمان سازمان تأمین اجتماعی. "
        "همهٔ مبلغ‌ها به **ریال** است."
    ),
    version="1.0.0",
    lifespan=_lifespan,
)


def _is_protected_path(path: str) -> bool:
    if path == "/api/v1/prescriptions" or path.startswith("/api/v1/prescriptions/"):
        return True
    if (path == "/api/v1/supplementary-contracts"
            or path.startswith("/api/v1/supplementary-contracts/")):
        return True
    if path == "/api/v1/users" or path.startswith("/api/v1/users/"):
        return True
    if path == "/api/v1/reports" or path.startswith("/api/v1/reports/"):
        return True
    if path == "/api/v1/dashboard" or path.startswith("/api/v1/dashboard/"):
        return True
    if path == "/api/v1/audit" or path.startswith("/api/v1/audit/"):
        return True
    if path == "/prescriptions" or path.startswith("/prescriptions/"):
        return True
    if path == "/contracts" or path.startswith("/contracts/"):
        return True
    if path == "/users" or path.startswith("/users/"):
        return True
    if path == "/reports" or path.startswith("/reports/"):
        return True
    if path == "/dashboard" or path.startswith("/dashboard/"):
        return True
    if path == "/audit" or path.startswith("/audit/"):
        return True
    return False


def _is_pharmacist_only_path(path: str) -> bool:
    return (
        path == "/users" or path.startswith("/users/")
        or path == "/api/v1/users" or path.startswith("/api/v1/users/")
        or path == "/audit" or path.startswith("/audit/")
        or path == "/api/v1/audit" or path.startswith("/api/v1/audit/")
    )


@app.middleware("http")
async def require_session(request: Request, call_next):
    path = request.url.path
    if not _is_protected_path(path):
        return await call_next(request)

    token = request.cookies.get(auth_service.COOKIE_NAME)
    user = None
    if token:
        with session_factory()() as session:
            user = auth_service.resolve_session(session, token)
            if user is None:
                log_user = auth_service.session_user_for_log(session, token)
                audit_service.record_event(
                    session,
                    "session_error",
                    username=(log_user.username if log_user else "نامشخص"),
                    full_name=(log_user.full_name if log_user else None),
                    role=(log_user.role if log_user else None),
                    description=f"نشست نامعتبر یا منقضی برای {request.method} {path}",
                    commit=True,
                )

    if user is None:
        if path.startswith("/api/"):
            return JSONResponse(
                status_code=401,
                content={"detail": "برای دسترسی به این بخش باید وارد شوید."},
            )
        return RedirectResponse(url="/login", status_code=303)

    if _is_pharmacist_only_path(path) and user.role != "pharmacist":
        with session_factory()() as session:
            audit_service.record_event(
                session,
                "session_error",
                username=user.username,
                full_name=user.full_name,
                role=user.role,
                description=f"دسترسی غیرمجاز به {request.method} {path}",
                commit=True,
            )
        if path.startswith("/api/"):
            return JSONResponse(
                status_code=403,
                content={"detail": "دسترسی به این بخش فقط برای نقش مسئول فنی مجاز است."},
            )
        return HTMLResponse(
            status_code=403,
            content=(
                "<!doctype html><html lang=\"fa\" dir=\"rtl\"><head>"
                "<meta charset=\"utf-8\"><title>دسترسی غیرمجاز</title></head>"
                "<body style=\"font-family:Vazirmatn,'Segoe UI',Tahoma,sans-serif;"
                "padding:24px;direction:rtl\"><h1>دسترسی غیرمجاز</h1>"
                "<p>این بخش فقط برای نقش مسئول فنی قابل دسترسی است.</p>"
                "<p><a href=\"/prescriptions/new\">بازگشت</a></p></body></html>"
            ),
        )

    request.state.user = user
    return await call_next(request)

DbSession = Annotated[Session, Depends(get_session)]


def _bool(value):
    return None if value is None else bool(value)


# --------------------------------------------------------------------------- #
# مدل‌های پاسخ
# --------------------------------------------------------------------------- #
class LoginRequest(BaseModel):
    username: str = Field(description="نام کاربری")
    password: str = Field(description="رمز عبور")


class UserOut(BaseModel):
    id: int = Field(description="شناسه کاربر")
    username: str = Field(description="نام کاربری")
    full_name: str = Field(description="نام کامل")
    role: str = Field(description="نقش: pharmacist یا operator")
    role_label: str = Field(description="نقش فارسی: مسئول فنی / اپراتور")


class LoginOut(BaseModel):
    user: UserOut
    message: str = Field(description="پیام نتیجهٔ ورود")


class UserAdminOut(BaseModel):
    id: int = Field(description="شناسه کاربر")
    username: str = Field(description="نام کاربری")
    full_name: str = Field(description="نام کامل")
    role: str = Field(description="نقش: pharmacist یا operator")
    role_label: str = Field(description="نقش فارسی")
    is_active: bool = Field(description="آیا حساب فعال است؟")
    last_login_at: str | None = Field(description="زمان آخرین ورود (ISO-8601 UTC)")
    created_at: str = Field(description="زمان ساخت حساب (ISO-8601 UTC)")


class UserCreateIn(BaseModel):
    full_name: str = Field(description="نام کامل")
    username: str = Field(description="نام کاربری")
    role: str = Field(description="نقش: pharmacist یا operator")
    password: str = Field(description="رمز عبور (حداقل ۸ نویسه)")
    is_active: bool = Field(default=True, description="آیا حساب فعال است؟")


class UserUpdateIn(BaseModel):
    full_name: str = Field(description="نام کامل")
    role: str = Field(description="نقش: pharmacist یا operator")
    is_active: bool = Field(description="آیا حساب فعال است؟")
    password: str | None = Field(default=None,
                                 description="رمز جدید (خالی یعنی بدون تغییر رمز)")


class DrugOut(BaseModel):
    code: str = Field(description="کد دارو")
    name: str = Field(description="نام دارو (ژنریک + شکل دارویی)")
    shape: str | None = Field(description="شکل دارویی، مثل TABLET یا INJECTION")
    insured: str | None = Field(description="وضعیت بیمه: است / نیست / صرفا مشمول یارانه دولت")
    hospital_only: bool | None = Field(description="بیمارستانی")
    office_presence: bool | None = Field(description="حضور در دفتر اسناد")
    dossier_required: bool | None = Field(description="پرونده‌ای")
    prescribe_cap: str | None = Field(description="سقف تجویز (متن سایت)")
    prescribe_cap_num: float | None = Field(description="سقف تجویز عددی، در صورت وجود")
    special_disease: bool | None = Field(description="صعب‌العلاج")
    barcode_required: bool | None = Field(description="نیاز به ثبت بارکد")
    e_prescription_only: bool | None = Field(description="صرفا با تجویز الکترونیک")
    price_without_subsidy_rial: int | None = Field(description="قیمت دارو بدون یارانه (ریال)")
    org_share_percent: float | None = Field(description="درصد سهم سازمان از قیمت بدون یارانه")
    gov_subsidy_rial: int | None = Field(description="یارانه دولت (ریال)")
    org_accepted_total_rial: int | None = Field(description="جمع مورد قبول سازمان (ریال)")
    updated_at: str | None = Field(description="زمان آخرین به‌روزرسانی رکورد (ISO-8601 UTC)")


class SpecialtyOut(BaseModel):
    code: str = Field(description="کد تخصص")
    name: str = Field(description="نام تخصص")
    status: str | None = Field(description="وضعیت (فعال / غیرفعال)")
    status_date: str | None = Field(description="تاریخ وضعیت")


class DrugDetail(DrugOut):
    specialties_related: list[SpecialtyOut] = Field(description="تخصص‌های مرتبط")
    specialties_non_related: list[SpecialtyOut] = Field(description="تخصص‌های نامرتبط")


class DrugSearchResult(BaseModel):
    total: int = Field(description="تعداد کل نتایج")
    limit: int
    offset: int
    items: list[DrugOut]


class RunQuality(BaseModel):
    complete: bool = Field(description="آیا اجرا کامل ثبت شده است (status = ok)")
    missing_rows: int | None = Field(description="فاصلهٔ ردیف اعلام‌شدهٔ سایت با ردیف خوانده‌شده")
    duplicate_rows: int = Field(description="ردیف‌های تکراری با محتوای یکسان")
    conflict_rows: int = Field(description="کدهای تکراری با محتوای متفاوت")
    note: str | None = Field(description="یادداشت اجرا")


class LatestRun(BaseModel):
    run_id: int
    started_at: str
    finished_at: str | None
    source_url: str
    page_last_update: str | None = Field(description="«آخرین بروزرسانی» اعلام‌شده در صفحهٔ سایت")
    status: str = Field(description="running | ok | partial")
    reported_rows: int | None = Field(description="تعداد ردیف اعلام‌شدهٔ سایت")
    scraped_rows: int = Field(description="تعداد کد داروی یکتای ذخیره‌شده")
    rows_seen: int = Field(description="تعداد ردیف خوانده‌شده پیش از حذف تکراری")
    quality: RunQuality


class PrescriptionCreate(BaseModel):
    national_code: str = Field(description="کد ملی ۱۰ رقمی؛ ارقام فارسی و عربی هم پذیرفته می‌شوند")
    tracking_code: str = Field(description="کد رهگیری نسخه")


class PrescriptionOut(BaseModel):
    id: int = Field(description="شمارهٔ ثبت نسخه")
    national_code: str = Field(description="کد ملی یکدست‌شده (ارقام لاتین)")
    tracking_code: str = Field(description="کد رهگیری یکدست‌شده (ارقام لاتین)")
    status: str = Field(description="کد وضعیت: pending_retrieval")
    status_label: str = Field(description="وضعیت فارسی: «در انتظار دریافت»")
    created_at: str = Field(description="زمان ثبت (ISO-8601 UTC)")
    message: str = Field(description="نتیجهٔ اعتبارسنجی برای نمایش به کاربر")


class RuleOut(BaseModel):
    code: str = Field(description="شناسه قانون")
    version: int = Field(description="نسخه قانون")
    check_type: str = Field(description="نوع بررسی")
    title: str = Field(description="عنوان فارسی بررسی")
    source: str = Field(description="منبع قانون")
    valid_from: str = Field(description="تاریخ شروع اعتبار (YYYY-MM-DD)")
    valid_until: str | None = Field(description="تاریخ پایان اعتبار؛ خالی یعنی تا اطلاع ثانوی")
    condition: dict = Field(description="شرط اجرای قانون")
    message: str = Field(description="پیام قابل فهم برای مسئول داروخانه")
    active: bool = Field(description="آیا این نسخه در تاریخ امروز قانون فعال است؟")


class PrescriptionItemCreate(BaseModel):
    drug_code: str = Field(description="کد دارو در فارماکوپه")
    quantity: Decimal | None = Field(default=None,
                                     description="تعداد/مقدار تجویزشده (اختیاری)")
    is_electronic: bool | None = Field(
        default=None,
        description="آیا قلم با تجویز الکترونیک است؟ خالی یعنی نامشخص",
    )


class BarcodeIn(BaseModel):
    barcode: str | None = Field(default=None, description="بارکد اصالت قلم دارویی")


class CheckResultOut(BaseModel):
    check_type: str = Field(description="نوع بررسی")
    title: str = Field(description="عنوان فارسی بررسی")
    status: str = Field(description="confirmed | rejected | human_review | insufficient_info | not_evaluable")
    status_label: str = Field(description="وضعیت فارسی بررسی")
    message: str = Field(description="پیام قابل فهم برای مسئول داروخانه")
    rule_code: str | None = Field(description="شناسه قانون اعمال‌شده")
    rule_version: int | None = Field(description="نسخه قانون اعمال‌شده")
    source: str | None = Field(description="منبع قانون")


class BaseInsuranceOut(BaseModel):
    calculable: bool = Field(description="آیا محاسبه با داده‌های فارماکوپه ممکن بود؟")
    quantity: float | None = Field(description="تعداد/مقدار قلم نسخه")
    total_rial: int | None = Field(description="مبلغ کل (ریال)")
    org_share_rial: int | None = Field(description="سهم سازمان (ریال)")
    subsidy_rial: int | None = Field(description="یارانه (ریال)")
    patient_share_rial: int | None = Field(description="سهم بیمار (ریال)")
    warnings: list[str] = Field(description="هشدارهای محاسبه (دادهٔ ناقص یا ناسازگار)")


class SupplementaryContractIn(BaseModel):
    name: str = Field(description="نام قرارداد")
    insurer: str = Field(description="بیمه‌گر / TPA (مثلاً Rasa TPA، بیمهٔ دی، پارسیان، نفت)")
    coverage_cap_rial: int = Field(description="سقف تعهد قرارداد (ریال)")
    franchise_percent: Decimal = Field(description="فرانشیز (درصد از سهم بیمار بیمهٔ پایه)")
    excluded_drug_codes: list[str] = Field(
        default_factory=list,
        description="کد داروهای مستثنا در این قرارداد",
    )


class SupplementaryContractOut(BaseModel):
    id: int = Field(description="شناسه قرارداد")
    name: str = Field(description="نام قرارداد")
    insurer: str = Field(description="بیمه‌گر / TPA")
    coverage_cap_rial: int = Field(description="سقف تعهد (ریال)")
    franchise_percent: float = Field(description="فرانشیز (درصد)")
    excluded_drug_codes: list[str] = Field(description="کد داروهای مستثنا")
    created_at: str = Field(description="زمان ثبت (ISO-8601 UTC)")
    updated_at: str = Field(description="زمان آخرین ویرایش (ISO-8601 UTC)")


class SupplementaryAssignment(BaseModel):
    contract_id: int | None = Field(
        default=None, description="شناسه قرارداد بیمهٔ تکمیلی؛ خالی یعنی بدون بیمهٔ تکمیلی"
    )


class SupplementaryItemOut(BaseModel):
    drug_code: str = Field(description="کد دارو")
    excluded: bool = Field(description="آیا دارو در استثناهای قرارداد است؟")
    base_patient_share_rial: int | None = Field(description="سهم بیمار بیمهٔ پایه (ریال)")
    supplementary_share_rial: int | None = Field(description="سهم بیمهٔ تکمیلی (ریال)")
    final_patient_share_rial: int | None = Field(description="سهم نهایی بیمار (ریال)")
    warnings: list[str] = Field(description="هشدارهای محاسبه برای این قلم")


class SupplementarySummaryOut(BaseModel):
    contract_id: int | None = Field(description="شناسه قرارداد اعمال‌شده")
    contract_name: str | None = Field(description="نام قرارداد اعمال‌شده")
    coverage_cap_rial: int | None = Field(description="سقف تعهد قرارداد (ریال)")
    franchise_percent: float | None = Field(description="فرانشیز قرارداد (درصد)")
    total_base_patient_share_rial: int | None = Field(description="جمع سهم بیمار بیمهٔ پایه (ریال)")
    total_supplementary_rial: int | None = Field(description="جمع سهم بیمهٔ تکمیلی (ریال)")
    total_final_patient_share_rial: int | None = Field(description="جمع سهم نهایی بیمار (ریال)")
    remaining_cap_rial: int | None = Field(description="سقف باقی‌ماندهٔ قرارداد (ریال)")
    warnings: list[str] = Field(description="هشدارهای محاسبه در سطح نسخه")


class DecisionIn(BaseModel):
    decision: str = Field(description="تصمیم: approved یا rejected")
    reason: str | None = Field(default=None, description="علت اختیاری تصمیم")


class DecisionOut(BaseModel):
    decision: str = Field(description="approved یا rejected")
    decision_label: str = Field(description="برچسب فارسی تصمیم")
    reason: str | None = Field(description="علت ثبت‌شده")
    decided_by_user_id: int | None = Field(description="شناسه کاربر تصمیم‌گیرنده")
    decided_by_name: str = Field(description="نام کامل تصمیم‌گیرنده")
    decided_by_username: str = Field(description="نام کاربری تصمیم‌گیرنده")
    decided_at: str = Field(description="زمان ثبت تصمیم (ISO-8601 UTC)")


DECISION_LABELS = {
    "approved": "تأییدشده",
    "rejected": "ردشده",
}


class ItemEvaluationOut(BaseModel):
    id: int = Field(description="شناسه قلم نسخه")
    drug_code: str = Field(description="کد دارو")
    drug_name: str | None = Field(description="نام دارو در فارماکوپه")
    barcode: str | None = Field(description="بارکد اصالت ثبت‌شده برای این قلم")
    quantity: float | None = Field(description="تعداد/مقدار تجویزشده")
    is_electronic: bool | None = Field(description="تجویز الکترونیک (خالی = نامشخص)")
    status: str = Field(description="وضعیت کلی قلم")
    status_label: str = Field(description="وضعیت فارسی کلی قلم")
    checks: list[CheckResultOut] = Field(description="نتیجهٔ هر بررسی")
    base_insurance: BaseInsuranceOut = Field(
        description="محاسبهٔ مبلغ کل، سهم سازمان، یارانه و سهم بیمار (ریال)"
    )
    supplementary: SupplementaryItemOut = Field(
        description="سهم بیمهٔ تکمیلی و سهم نهایی بیمار (ریال)"
    )
    decision: DecisionOut | None = Field(
        description="آخرین تصمیم انسانی ثبت‌شده برای این قلم (در صورت وجود)"
    )


class RetrievalInfoOut(BaseModel):
    message: str | None = Field(description="پیام آخرین تلاش دریافت از سامانهٔ تأمین")
    retrieved_at: str | None = Field(description="زمان موفق دریافت (ISO-8601 UTC)")
    patient_name: str | None = Field(description="نام بیمار (در صورت دریافت؛ نامشخص اگر موجود نبود)")
    prescription_date: str | None = Field(description="تاریخ نسخه (یا نامشخص)")
    doctor_name: str | None = Field(description="پزشک تجویزکننده (یا نامشخص)")
    doctor_specialty: str | None = Field(description="تخصص پزشک (یا نامشخص)")
    upstream_status: str | None = Field(description="وضعیت نسخه در سامانهٔ تأمین (یا نامشخص)")
    has_raw_response: bool = Field(description="آیا پاسخ خام سرویس ذخیره شده است؟")


class PrescriptionEvaluationOut(BaseModel):
    prescription_id: int = Field(description="شناسه نسخه")
    tracking_code: str = Field(description="کد رهگیری نسخه")
    status: str = Field(description="کد وضعیت نسخه")
    status_label: str = Field(description="وضعیت فارسی نسخه")
    created_at: str = Field(description="زمان ثبت نسخه (ISO-8601 UTC)")
    items: list[ItemEvaluationOut] = Field(description="اقلام نسخه و نتیجهٔ بررسی")
    supplementary_summary: SupplementarySummaryOut = Field(
        description="خلاصهٔ سهم بیمهٔ تکمیلی و سهم نهایی بیمار (ریال)"
    )
    retrieval: RetrievalInfoOut = Field(
        description="وضعیت دریافت نسخه از سامانهٔ تأمین اجتماعی"
    )


class ReportPrescriptionRow(BaseModel):
    prescription_id: int = Field(description="شناسه نسخه")
    item_count: int = Field(description="تعداد اقلام نسخه")
    status: str = Field(description="کد وضعیت نسخه")
    status_label: str = Field(description="وضعیت فارسی نسخه")
    created_at: str = Field(description="زمان ثبت نسخه (ISO-8601 UTC)")
    total_base_patient_share_rial: Decimal | None = Field(
        description="جمع سهم بیمار بیمهٔ پایه (ریال)"
    )
    total_supplementary_rial: Decimal | None = Field(
        description="جمع سهم بیمهٔ تکمیلی (ریال)"
    )
    total_final_patient_share_rial: Decimal | None = Field(
        description="جمع سهم نهایی بیمار (ریال)"
    )


class ReportSummaryOut(BaseModel):
    prescription_count: int = Field(description="تعداد نسخه‌ها در بازهٔ گزارش")
    total_base_patient_share_rial: Decimal | None = Field(
        description="جمع سهم بیمار بیمهٔ پایه همهٔ نسخه‌ها (ریال)"
    )
    total_supplementary_rial: Decimal | None = Field(
        description="جمع سهم بیمهٔ تکمیلی همهٔ نسخه‌ها (ریال)"
    )
    total_final_patient_share_rial: Decimal | None = Field(
        description="جمع سهم نهایی بیمار همهٔ نسخه‌ها (ریال)"
    )


class PrescriptionReportOut(BaseModel):
    from_date: str | None = Field(description="تاریخ شروع بازه (YYYY-MM-DD)")
    to_date: str | None = Field(description="تاریخ پایان بازه (YYYY-MM-DD)")
    status: str | None = Field(description="فیلتر وضعیت نسخه")
    summary: ReportSummaryOut = Field(description="کارت‌های خلاصهٔ گزارش")
    items: list[ReportPrescriptionRow] = Field(description="فهرست نسخه‌های گزارش")


class DashboardDailyPoint(BaseModel):
    date: str = Field(description="تاریخ روز (YYYY-MM-DD)")
    count: int = Field(description="تعداد نسخه‌های ثبت‌شده در این روز")


class DashboardTopDrug(BaseModel):
    drug_code: str = Field(description="کد دارو")
    drug_name: str | None = Field(description="نام دارو در فارماکوپه")
    count: int = Field(description="تعداد اقلام ثبت‌شده از این دارو")


class DashboardTopStatus(BaseModel):
    status: str = Field(description="کد وضعیت نسخه")
    status_label: str = Field(description="وضعیت فارسی نسخه")
    count: int = Field(description="تعداد نسخه‌های این وضعیت")


class DashboardSummaryOut(BaseModel):
    from_date: str | None = Field(description="تاریخ شروع بازه (YYYY-MM-DD)")
    to_date: str | None = Field(description="تاریخ پایان بازه (YYYY-MM-DD)")
    prescription_count: int = Field(description="تعداد کل نسخه‌ها")
    item_count: int = Field(description="تعداد کل اقلام نسخه‌ها")
    human_review_item_count: int = Field(
        description="تعداد اقلام با وضعیت نیازمند بررسی انسانی"
    )
    rejected_item_count: int = Field(description="تعداد اقلام با وضعیت ردشده")
    total_final_patient_share_rial: Decimal | None = Field(
        description="جمع سهم نهایی بیمار (ریال)"
    )
    total_supplementary_rial: Decimal | None = Field(
        description="جمع سهم بیمهٔ تکمیلی (ریال)"
    )
    daily_trend: list[DashboardDailyPoint] = Field(
        description="روند روزانهٔ تعداد نسخه‌ها"
    )
    top_drugs: list[DashboardTopDrug] = Field(
        description="پنج داروی پرتکرار اقلام نسخه‌ها"
    )
    top_statuses: list[DashboardTopStatus] = Field(
        description="پنج وضعیت پرتکرار نسخه‌ها"
    )


class AuditEventOut(BaseModel):
    id: int = Field(description="شناسه رویداد")
    created_at: str = Field(description="زمان رویداد (ISO-8601 UTC)")
    username: str = Field(description="نام کاربری")
    full_name: str | None = Field(description="نام کامل کاربر")
    role: str | None = Field(description="نقش کاربر")
    role_label: str = Field(description="نقش فارسی")
    event_type: str = Field(description="نوع رویداد")
    event_label: str = Field(description="نوع رویداد به فارسی")
    description: str | None = Field(description="توضیح کوتاه رویداد")


class AuditListOut(BaseModel):
    from_date: str | None = Field(description="تاریخ شروع بازه (YYYY-MM-DD)")
    to_date: str | None = Field(description="تاریخ پایان بازه (YYYY-MM-DD)")
    username: str | None = Field(description="فیلتر نام کاربری")
    event_type: str | None = Field(description="فیلتر نوع رویداد")
    events: list[AuditEventOut] = Field(description="رویدادهای ممیزی")


# --------------------------------------------------------------------------- #
# تبدیل مدل‌ها
# --------------------------------------------------------------------------- #
def _drug_out(d: Drug) -> DrugOut:
    return DrugOut(
        code=d.code,
        name=d.name,
        shape=d.shape,
        insured=d.insured,
        hospital_only=_bool(d.hospital_only),
        office_presence=_bool(d.office_presence),
        dossier_required=_bool(d.dossier_required),
        prescribe_cap=d.prescribe_cap,
        prescribe_cap_num=d.prescribe_cap_num,
        special_disease=_bool(d.special_disease),
        barcode_required=_bool(d.barcode_required),
        e_prescription_only=_bool(d.e_prescription_only),
        price_without_subsidy_rial=d.price_without_subsidy,
        org_share_percent=d.org_share_percent,
        gov_subsidy_rial=d.gov_subsidy,
        org_accepted_total_rial=d.org_accepted_total,
        updated_at=d.updated_at,
    )


def _load_rules(session: Session) -> list[Rule]:
    ensure_default_rules(session)
    return list(session.scalars(
        select(Rule).order_by(Rule.code, Rule.version)
    ).all())


def _rule_out(rule: Rule, active_keys: set[tuple[str, int]]) -> RuleOut:
    try:
        condition = json.loads(rule.condition)
    except (TypeError, ValueError):
        condition = {"raw": rule.condition}
    if not isinstance(condition, dict):
        condition = {"raw": condition}
    return RuleOut(
        code=rule.code,
        version=rule.version,
        check_type=rule.check_type,
        title=CHECK_TITLES.get(rule.check_type, rule.check_type),
        source=rule.source,
        valid_from=rule.valid_from,
        valid_until=rule.valid_until,
        condition=condition,
        message=rule.message,
        active=(rule.code, rule.version) in active_keys,
    )


def _check_out(result) -> CheckResultOut:
    return CheckResultOut(
        check_type=result.check_type,
        title=result.title,
        status=result.status,
        status_label=result.status_label,
        message=result.message,
        rule_code=result.rule_code,
        rule_version=result.rule_version,
        source=result.source,
    )


def _base_insurance_out(item: PrescriptionItem,
                        drug: Drug | None) -> BaseInsuranceOut:
    quantity = float(item.quantity) if item.quantity is not None else None
    if drug is None:
        return BaseInsuranceOut(
            calculable=False,
            quantity=quantity,
            total_rial=None,
            org_share_rial=None,
            subsidy_rial=None,
            patient_share_rial=None,
            warnings=["دارو در فارماکوپه پیدا نشد؛ محاسبهٔ سهم بیمهٔ پایه ممکن نیست."],
        )

    missing: list[str] = []
    if item.quantity is None:
        missing.append("تعداد/مقدار قلم نسخه مشخص نیست.")
    if drug.price_without_subsidy is None:
        missing.append("قیمت دارو بدون یارانه در فارماکوپه ثبت نشده است.")
    if drug.org_share_percent is None:
        missing.append("درصد سهم سازمان در فارماکوپه ثبت نشده است.")
    if drug.org_accepted_total is None:
        missing.append("جمع مورد قبول سازمان در فارماکوپه ثبت نشده است.")

    if missing:
        return BaseInsuranceOut(
            calculable=False,
            quantity=quantity,
            total_rial=None,
            org_share_rial=None,
            subsidy_rial=None,
            patient_share_rial=None,
            warnings=missing,
        )

    try:
        result = calculate_base_insurance(
            drug.price_without_subsidy,
            drug.org_share_percent,
            drug.org_accepted_total,
            item.quantity,
        )
    except ValueError as exc:
        return BaseInsuranceOut(
            calculable=False,
            quantity=quantity,
            total_rial=None,
            org_share_rial=None,
            subsidy_rial=None,
            patient_share_rial=None,
            warnings=[str(exc)],
        )

    return BaseInsuranceOut(
        calculable=True,
        quantity=float(result.quantity),
        total_rial=result.total_rial,
        org_share_rial=result.org_share_rial,
        subsidy_rial=result.subsidy_rial,
        patient_share_rial=result.patient_share_rial,
        warnings=list(result.warnings),
    )


def _contract_codes(contract: SupplementaryContract) -> list[str]:
    try:
        parsed = json.loads(contract.excluded_drug_codes or "[]")
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    return [str(code) for code in parsed if str(code).strip()]


def _contract_out(contract: SupplementaryContract) -> SupplementaryContractOut:
    return SupplementaryContractOut(
        id=contract.id,
        name=contract.name,
        insurer=contract.insurer,
        coverage_cap_rial=contract.coverage_cap_rial,
        franchise_percent=float(contract.franchise_percent),
        excluded_drug_codes=_contract_codes(contract),
        created_at=contract.created_at,
        updated_at=contract.updated_at,
    )


def _normalize_contract_payload(
    payload: SupplementaryContractIn,
) -> tuple[str, str, int, Decimal, list[str]]:
    name = (payload.name or "").strip()
    if not name:
        raise HTTPException(status_code=422, detail="نام قرارداد را وارد کنید.")
    if len(name) > 200:
        raise HTTPException(status_code=422, detail="نام قرارداد بیش از حد بلند است.")

    insurer = (payload.insurer or "").strip()
    if not insurer:
        raise HTTPException(status_code=422,
                            detail="نام بیمه‌گر / TPA را وارد کنید.")
    if len(insurer) > 100:
        raise HTTPException(status_code=422,
                            detail="نام بیمه‌گر / TPA بیش از حد بلند است.")

    if payload.coverage_cap_rial < 0:
        raise HTTPException(status_code=422, detail="سقف تعهد نباید منفی باشد.")
    if payload.coverage_cap_rial > 10 ** 15:
        raise HTTPException(status_code=422, detail="سقف تعهد بیش از حد بزرگ است.")

    franchise = Decimal(payload.franchise_percent)
    if franchise < 0 or franchise > 100:
        raise HTTPException(status_code=422,
                            detail="فرانشیز باید بین ۰ تا ۱۰۰ درصد باشد.")
    franchise = franchise.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    codes: list[str] = []
    seen: set[str] = set()
    for raw in payload.excluded_drug_codes:
        code = _norm(raw)
        if not code:
            continue
        if len(code) > 64:
            raise HTTPException(status_code=422,
                                detail="کد داروی مستثنا بیش از حد بلند است.")
        if code not in seen:
            seen.add(code)
            codes.append(code)

    return name, insurer, payload.coverage_cap_rial, franchise, codes


def _supplementary_item_out(line) -> SupplementaryItemOut:
    return SupplementaryItemOut(
        drug_code=line.drug_code,
        excluded=line.excluded,
        base_patient_share_rial=line.base_patient_share_rial,
        supplementary_share_rial=line.supplementary_share_rial,
        final_patient_share_rial=line.final_patient_share_rial,
        warnings=list(line.warnings),
    )


def _decision_out(row: PrescriptionItemDecision) -> DecisionOut:
    return DecisionOut(
        decision=row.decision,
        decision_label=DECISION_LABELS.get(row.decision, row.decision),
        reason=row.reason,
        decided_by_user_id=row.decided_by_user_id,
        decided_by_name=row.decided_by_name,
        decided_by_username=row.decided_by_username,
        decided_at=row.decided_at,
    )


def _prescription_evaluation(session: Session,
                             prescription: Prescription) -> PrescriptionEvaluationOut:
    rules = _load_rules(session)
    items = list(session.scalars(
        select(PrescriptionItem)
        .where(PrescriptionItem.prescription_id == prescription.id)
        .order_by(PrescriptionItem.id)
    ).all())

    latest_decisions: dict[int, PrescriptionItemDecision] = {}
    item_ids = [item.id for item in items]
    if item_ids:
        decisions = session.scalars(
            select(PrescriptionItemDecision)
            .where(PrescriptionItemDecision.prescription_item_id.in_(item_ids))
            .order_by(PrescriptionItemDecision.id)
        ).all()
        for decision in decisions:
            latest_decisions[decision.prescription_item_id] = decision

    drugs: dict[str, Drug] = {}
    codes = {item.drug_code for item in items}
    if codes:
        rows = session.scalars(select(Drug).where(Drug.code.in_(codes))).all()
        drugs = {d.code: d for d in rows}

    today = date.today().isoformat()
    prepared = []
    for item in items:
        drug = drugs.get(item.drug_code)
        results = evaluate_item(drug, item, rules, today)
        status = aggregate_status(results)
        prepared.append((item, drug, results, status,
                         _base_insurance_out(item, drug)))

    base_items = [
        (item.drug_code,
         base.patient_share_rial if base.calculable else None)
        for item, _drug, _results, _status, base in prepared
    ]

    contract: SupplementaryContract | None = None
    if prescription.supplementary_contract_id is not None:
        contract = session.get(SupplementaryContract,
                               prescription.supplementary_contract_id)

    if contract is not None:
        supp_result = calculate_supplementary(
            base_items,
            contract.coverage_cap_rial,
            contract.franchise_percent,
            _contract_codes(contract),
            contract_id=contract.id,
            contract_name=contract.name,
        )
    else:
        supp_result = calculate_without_contract(base_items)

    item_outs: list[ItemEvaluationOut] = []
    for (item, drug, results, status, base), line in zip(prepared,
                                                          supp_result.lines):
        item_outs.append(ItemEvaluationOut(
            id=item.id,
            drug_code=item.drug_code,
            drug_name=drug.name if drug is not None else None,
            barcode=item.barcode,
            quantity=float(item.quantity) if item.quantity is not None else None,
            is_electronic=item.is_electronic,
            status=status,
            status_label=STATUS_LABELS[status],
            checks=[_check_out(r) for r in results],
            base_insurance=base,
            supplementary=_supplementary_item_out(line),
            decision=(_decision_out(latest_decisions[item.id])
                      if item.id in latest_decisions else None),
        ))

    summary = SupplementarySummaryOut(
        contract_id=supp_result.contract_id,
        contract_name=supp_result.contract_name,
        coverage_cap_rial=supp_result.coverage_cap_rial,
        franchise_percent=(float(supp_result.franchise_percent)
                           if supp_result.franchise_percent is not None else None),
        total_base_patient_share_rial=supp_result.total_base_patient_share_rial,
        total_supplementary_rial=supp_result.total_supplementary_rial,
        total_final_patient_share_rial=supp_result.total_final_patient_share_rial,
        remaining_cap_rial=supp_result.remaining_cap_rial,
        warnings=list(supp_result.warnings),
    )

    return PrescriptionEvaluationOut(
        prescription_id=prescription.id,
        tracking_code=prescription.tracking_code,
        status=prescription.status,
        status_label=PRESCRIPTION_STATUS_LABELS.get(prescription.status,
                                                    prescription.status),
        created_at=prescription.created_at,
        items=item_outs,
        supplementary_summary=summary,
        retrieval=RetrievalInfoOut(
            message=prescription.retrieval_message,
            retrieved_at=prescription.retrieved_at,
            patient_name=prescription.patient_name,
            prescription_date=prescription.prescription_date,
            doctor_name=prescription.doctor_name,
            doctor_specialty=prescription.doctor_specialty,
            upstream_status=prescription.upstream_status,
            has_raw_response=bool(prescription.raw_response),
        ),
    )


# --------------------------------------------------------------------------- #
# مسیرها
# --------------------------------------------------------------------------- #
@app.get("/", summary="راهنمای سرویس")
def root():
    return {
        "سرویس": "فارماکوپهٔ تأمین اجتماعی",
        "مستندات": "/docs",
        "ورود": "/login",
        "جست‌وجوی دارو": "/api/v1/drugs?q=verapamil",
        "آخرین اجرا": "/api/v1/runs/latest",
        "فرم ثبت نسخه": "/prescriptions/new",
        "صفحهٔ نسخه": "/prescriptions/{id}",
        "قوانین": "/api/v1/rules",
        "قراردادهای بیمهٔ تکمیلی": "/contracts",
        "گزارش روزانه": "/reports",
        "داشبورد": "/dashboard",
        "ممیزی": "/audit",
    }


def _user_out(user) -> UserOut:
    return UserOut(
        id=user.id,
        username=user.username,
        full_name=user.full_name,
        role=user.role,
        role_label=auth_service.role_label(user.role),
    )


def _actor_kwargs(request: Request) -> dict:
    user = getattr(request.state, "user", None)
    if user is None:
        return {}
    return {
        "username": user.username,
        "full_name": user.full_name,
        "role": user.role,
    }


def _notify_prescription_action(request: Request, prescription_id: int,
                                status_label: str) -> None:
    configured = (os.environ.get("TAMIN_PUBLIC_URL") or "").strip().rstrip("/")
    base_url = configured or str(request.base_url).rstrip("/")
    telegram_notifier.send_action_notification(
        prescription_id,
        status_label,
        base_url=base_url,
    )


@app.get("/login", response_class=HTMLResponse, summary="صفحهٔ ورود کاربران")
def login_page():
    return HTMLResponse(LOGIN_PAGE.read_text(encoding="utf-8"))


@app.get("/auth-bar.js", summary="اسکریپت نوار کاربر در صفحه‌های داخلی")
def auth_bar_script():
    return Response(content=AUTH_BAR_JS.read_text(encoding="utf-8"),
                    media_type="application/javascript")


@app.post(
    "/api/v1/auth/login",
    response_model=LoginOut,
    summary="ورود با نام کاربری و رمز عبور",
)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    session: DbSession,
):
    auth_service.ensure_initial_admin(session)
    user = auth_service.authenticate_user(session, payload.username,
                                          payload.password)
    if user is None:
        audit_service.record_event(
            session,
            "login_failed",
            username=(payload.username or "").strip() or None,
            description="تلاش ناموفق برای ورود به سامانه",
            commit=True,
        )
        raise HTTPException(status_code=401,
                            detail="نام کاربری یا رمز عبور نادرست است.")

    ttl = auth_service.session_ttl_seconds()
    token, _expires_at = auth_service.create_session(session, user, ttl)
    audit_service.record_event(
        session,
        "login_success",
        username=user.username,
        full_name=user.full_name,
        role=user.role,
        description="ورود موفق به سامانه",
        commit=True,
    )
    secure = (os.environ.get("TAMIN_COOKIE_SECURE", "").strip().lower()
              in {"1", "true", "yes", "on"}
              or request.url.scheme == "https")
    response.set_cookie(
        key=auth_service.COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=secure,
        max_age=ttl,
        path="/",
    )
    return LoginOut(user=_user_out(user), message="ورود موفقیت‌آمیز بود.")


@app.post("/api/v1/auth/logout", summary="خروج و ابطال نشست")
def logout(request: Request, response: Response, session: DbSession):
    token = request.cookies.get(auth_service.COOKIE_NAME)
    user = auth_service.resolve_session(session, token) if token else None
    if token:
        auth_service.revoke_session(session, token)
    if user is not None:
        audit_service.record_event(
            session,
            "logout",
            username=user.username,
            full_name=user.full_name,
            role=user.role,
            description="خروج از حساب کاربری",
            commit=True,
        )
    response.delete_cookie(
        key=auth_service.COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
    )
    return {"message": "از حساب خارج شدید."}


@app.get(
    "/api/v1/auth/me",
    response_model=UserOut,
    summary="اطلاعات کاربر واردشده",
)
def me(request: Request, session: DbSession):
    token = request.cookies.get(auth_service.COOKIE_NAME)
    user = auth_service.resolve_session(session, token)
    if user is None:
        raise HTTPException(status_code=401,
                            detail="برای دسترسی به این بخش باید وارد شوید.")
    return _user_out(user)


def _admin_user_out(user: AppUser) -> UserAdminOut:
    return UserAdminOut(
        id=user.id,
        username=user.username,
        full_name=user.full_name,
        role=user.role,
        role_label=auth_service.role_label(user.role),
        is_active=bool(user.is_active),
        last_login_at=user.last_login_at,
        created_at=user.created_at,
    )


def _clean_full_name(value: str) -> str:
    text = (value or "").strip()
    if not text:
        raise HTTPException(status_code=422, detail="نام کامل را وارد کنید.")
    if len(text) > 200:
        raise HTTPException(status_code=422,
                            detail="نام کامل بیش از حد بلند است.")
    return text


def _clean_username(value: str) -> str:
    text = (value or "").strip()
    if not text:
        raise HTTPException(status_code=422, detail="نام کاربری را وارد کنید.")
    if len(text) < 3:
        raise HTTPException(status_code=422,
                            detail="نام کاربری باید حداقل ۳ نویسه باشد.")
    if len(text) > 100:
        raise HTTPException(status_code=422,
                            detail="نام کاربری بیش از حد بلند است.")
    if any(ch.isspace() for ch in text):
        raise HTTPException(status_code=422,
                            detail="نام کاربری نباید فاصله داشته باشد.")
    return text


def _clean_role(value: str) -> str:
    role = (value or "").strip().lower()
    if role not in auth_service.ROLE_LABELS:
        raise HTTPException(status_code=422,
                            detail="نقش انتخاب‌شده معتبر نیست.")
    return role


def _clean_password(value: str | None, required: bool) -> str | None:
    if value is None or not value:
        if required:
            raise HTTPException(status_code=422, detail="رمز عبور را وارد کنید.")
        return None
    if len(value) < 8:
        raise HTTPException(status_code=422,
                            detail="رمز عبور باید حداقل ۸ نویسه باشد.")
    if len(value) > 200:
        raise HTTPException(status_code=422,
                            detail="رمز عبور بیش از حد بلند است.")
    return value


@app.get(
    "/users",
    response_class=HTMLResponse,
    summary="پنل مدیریت کاربران و نقش‌ها (مسئول فنی)",
)
def users_page():
    return HTMLResponse(USERS_PAGE.read_text(encoding="utf-8"))


@app.get(
    "/api/v1/users",
    response_model=list[UserAdminOut],
    summary="فهرست کاربران (فقط مسئول فنی)",
)
def list_users(session: DbSession):
    rows = session.scalars(select(AppUser).order_by(AppUser.id)).all()
    return [_admin_user_out(user) for user in rows]


@app.post(
    "/api/v1/users",
    response_model=UserAdminOut,
    status_code=201,
    summary="افزودن کاربر جدید (فقط مسئول فنی)",
)
def create_user(payload: UserCreateIn, request: Request, session: DbSession):
    full_name = _clean_full_name(payload.full_name)
    username = _clean_username(payload.username)
    role = _clean_role(payload.role)
    password = _clean_password(payload.password, required=True)

    existing = session.scalar(select(AppUser).where(AppUser.username == username))
    if existing is not None:
        raise HTTPException(status_code=409,
                            detail="این نام کاربری قبلاً ثبت شده است.")

    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    user = AppUser(
        username=username,
        password_hash=auth_service.hash_password(password),
        full_name=full_name,
        role=role,
        is_active=bool(payload.is_active),
        created_at=now,
        last_login_at=None,
    )
    session.add(user)
    audit_service.record_event(
        session,
        "user_created",
        description=f"کاربر «{username}» با نقش {auth_service.role_label(role)} ساخته شد",
        **_actor_kwargs(request),
    )
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409,
                            detail="این نام کاربری قبلاً ثبت شده است.") from None
    session.refresh(user)
    return _admin_user_out(user)


@app.put(
    "/api/v1/users/{user_id}",
    response_model=UserAdminOut,
    summary="ویرایش کاربر، نقش، وضعیت فعال و رمز عبور (فقط مسئول فنی)",
)
def update_user(user_id: int, payload: UserUpdateIn, request: Request,
                session: DbSession):
    user = session.get(AppUser, user_id)
    if user is None:
        raise HTTPException(status_code=404,
                            detail="کاربری با این شناسه پیدا نشد.")

    full_name = _clean_full_name(payload.full_name)
    role = _clean_role(payload.role)
    new_password = _clean_password(payload.password, required=False)

    changes: list[str] = []
    if user.full_name != full_name:
        changes.append("نام کامل")
    if user.role != role:
        changes.append("نقش")
    if bool(user.is_active) != bool(payload.is_active):
        changes.append("وضعیت فعال")
    if new_password is not None:
        changes.append("رمز عبور")

    user.full_name = full_name
    user.role = role
    user.is_active = bool(payload.is_active)
    if new_password is not None:
        user.password_hash = auth_service.hash_password(new_password)
    description = f"کاربر «{user.username}» ویرایش شد"
    if changes:
        description += " (" + "، ".join(changes) + ")"
    audit_service.record_event(
        session,
        "user_updated",
        description=description,
        **_actor_kwargs(request),
    )
    session.commit()
    session.refresh(user)
    return _admin_user_out(user)


@app.get(
    "/contracts",
    response_class=HTMLResponse,
    summary="پنل مدیریت قراردادهای بیمهٔ تکمیلی (صفحهٔ وب فارسی)",
)
def contracts_page():
    return HTMLResponse(CONTRACTS_PAGE.read_text(encoding="utf-8"))


@app.get(
    "/prescriptions/new",
    response_class=HTMLResponse,
    summary="فرم ثبت نسخه (صفحهٔ وب فارسی)",
)
def prescription_form():
    return HTMLResponse(PRESCRIPTION_FORM.read_text(encoding="utf-8"))


@app.get(
    "/prescriptions/{prescription_id}/print",
    response_class=HTMLResponse,
    summary="برگهٔ چاپی خلاصهٔ نسخه",
)
def prescription_print_page(prescription_id: int, session: DbSession):
    prescription = session.get(Prescription, prescription_id)
    if prescription is None:
        raise HTTPException(status_code=404, detail="نسخه‌ای با این شناسه پیدا نشد")
    return HTMLResponse(PRESCRIPTION_PRINT.read_text(encoding="utf-8"))


@app.get(
    "/prescriptions/{prescription_id}",
    response_class=HTMLResponse,
    summary="صفحهٔ نسخه و نتیجهٔ بررسی قوانین",
)
def prescription_page(prescription_id: int, session: DbSession):
    prescription = session.get(Prescription, prescription_id)
    if prescription is None:
        raise HTTPException(status_code=404, detail="نسخه‌ای با این شناسه پیدا نشد")
    return HTMLResponse(PRESCRIPTION_DETAIL.read_text(encoding="utf-8"))


@app.post(
    "/api/v1/prescriptions",
    response_model=PrescriptionOut,
    status_code=201,
    summary="ثبت نسخهٔ خام و اعتبارسنجی کد ملی",
)
def create_prescription(payload: PrescriptionCreate, session: DbSession):
    valid, national_code, message = validate_national_code(payload.national_code)
    if not valid:
        raise HTTPException(status_code=422, detail=message)

    tracking_code = normalize_digits(payload.tracking_code)
    if not tracking_code:
        raise HTTPException(status_code=422, detail="کد رهگیری نسخه را وارد کنید.")
    if len(tracking_code) > 100:
        raise HTTPException(status_code=422, detail="کد رهگیری نسخه بیش از حد بلند است.")

    prescription = Prescription(
        national_code=national_code,
        tracking_code=tracking_code,
        status="pending_retrieval",
        created_at=datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
    )
    session.add(prescription)
    session.commit()
    session.refresh(prescription)

    return PrescriptionOut(
        id=prescription.id,
        national_code=prescription.national_code,
        tracking_code=prescription.tracking_code,
        status=prescription.status,
        status_label=PRESCRIPTION_STATUS_LABELS.get(prescription.status,
                                                    prescription.status),
        created_at=prescription.created_at,
        message="کد ملی معتبر است؛ نسخه با وضعیت «در انتظار دریافت» ثبت شد.",
    )


@app.get(
    "/api/v1/rules",
    response_model=list[RuleOut],
    summary="فهرست قوانین نسخه‌بندی‌شده",
)
def list_rules(session: DbSession):
    today = date.today().isoformat()
    rules = _load_rules(session)
    active_keys = {(r.code, r.version) for r in active_rules(rules, today)}
    return [_rule_out(rule, active_keys) for rule in rules]


@app.post(
    "/api/v1/prescriptions/{prescription_id}/items",
    response_model=ItemEvaluationOut,
    status_code=201,
    summary="افزودن قلم دارویی به نسخه و بررسی آن با قوانین",
)
def add_prescription_item(
    prescription_id: int,
    payload: PrescriptionItemCreate,
    request: Request,
    session: DbSession,
):
    prescription = session.get(Prescription, prescription_id)
    if prescription is None:
        raise HTTPException(status_code=404, detail="نسخه‌ای با این شناسه پیدا نشد")

    drug_code = _norm(payload.drug_code)
    if not drug_code:
        raise HTTPException(status_code=422, detail="کد دارو را وارد کنید.")
    if len(drug_code) > 64:
        raise HTTPException(status_code=422, detail="کد دارو بیش از حد بلند است.")
    if payload.quantity is not None and payload.quantity <= 0:
        raise HTTPException(status_code=422,
                            detail="مقدار/تعداد باید بزرگ‌تر از صفر باشد.")

    item = PrescriptionItem(
        prescription_id=prescription_id,
        drug_code=drug_code,
        quantity=payload.quantity,
        is_electronic=payload.is_electronic,
        created_at=datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
    )
    session.add(item)
    session.commit()
    session.refresh(item)

    evaluation = _prescription_evaluation(session, prescription)
    entry = next(entry for entry in evaluation.items if entry.id == item.id)
    if entry.status == HUMAN_REVIEW:
        _notify_prescription_action(
            request, prescription_id, STATUS_LABELS[HUMAN_REVIEW]
        )
    return entry


@app.put(
    "/api/v1/prescriptions/{prescription_id}/items/{item_id}/barcode",
    response_model=PrescriptionEvaluationOut,
    summary="ثبت یا ویرایش بارکد اصالت یک قلم نسخه",
)
def set_prescription_item_barcode(
    prescription_id: int,
    item_id: int,
    payload: BarcodeIn,
    session: DbSession,
):
    prescription = session.get(Prescription, prescription_id)
    if prescription is None:
        raise HTTPException(status_code=404, detail="نسخه‌ای با این شناسه پیدا نشد")

    item = session.get(PrescriptionItem, item_id)
    if item is None or item.prescription_id != prescription_id:
        raise HTTPException(status_code=404,
                            detail="قلم نسخه با این شناسه پیدا نشد.")

    ok, barcode, message = validate_barcode(payload.barcode)
    if not ok:
        raise HTTPException(status_code=422, detail=message)

    item.barcode = barcode
    session.commit()
    session.refresh(item)
    return _prescription_evaluation(session, prescription)


@app.post(
    "/api/v1/prescriptions/{prescription_id}/items/{item_id}/decision",
    response_model=PrescriptionEvaluationOut,
    summary="ثبت یا تغییر تصمیم انسانی برای یک قلم نسخه",
)
def decide_prescription_item(
    prescription_id: int,
    item_id: int,
    payload: DecisionIn,
    request: Request,
    session: DbSession,
):
    prescription = session.get(Prescription, prescription_id)
    if prescription is None:
        raise HTTPException(status_code=404, detail="نسخه‌ای با این شناسه پیدا نشد")

    item = session.get(PrescriptionItem, item_id)
    if item is None or item.prescription_id != prescription_id:
        raise HTTPException(status_code=404,
                            detail="قلم نسخه با این شناسه پیدا نشد.")

    decision = (payload.decision or "").strip().lower()
    if decision not in DECISION_LABELS:
        raise HTTPException(status_code=422,
                            detail="تصمیم انتخاب‌شده معتبر نیست.")

    reason = (payload.reason or "").strip() or None
    if reason is not None and len(reason) > 1000:
        raise HTTPException(status_code=422,
                            detail="علت تصمیم بیش از حد بلند است.")

    user = getattr(request.state, "user", None)
    if user is None:
        raise HTTPException(status_code=401,
                            detail="برای دسترسی به این بخش باید وارد شوید.")

    session.add(PrescriptionItemDecision(
        prescription_item_id=item.id,
        decision=decision,
        reason=reason,
        decided_by_user_id=user.id,
        decided_by_name=user.full_name,
        decided_by_username=user.username,
        decided_at=datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
    ))
    session.commit()
    return _prescription_evaluation(session, prescription)


@app.get(
    "/api/v1/prescriptions/{prescription_id}/evaluation",
    response_model=PrescriptionEvaluationOut,
    summary="نتیجهٔ بررسی قوانین اقلام نسخه و محاسبهٔ سهم تکمیلی",
)
def evaluate_prescription(prescription_id: int, session: DbSession):
    prescription = session.get(Prescription, prescription_id)
    if prescription is None:
        raise HTTPException(status_code=404, detail="نسخه‌ای با این شناسه پیدا نشد")
    return _prescription_evaluation(session, prescription)


@app.post(
    "/api/v1/prescriptions/{prescription_id}/retrieve",
    response_model=PrescriptionEvaluationOut,
    summary="دریافت نسخه و اقلام آن از سامانهٔ تأمین اجتماعی",
)
def retrieve_prescription_from_tamin(prescription_id: int, request: Request,
                                     session: DbSession):
    prescription = session.get(Prescription, prescription_id)
    if prescription is None:
        raise HTTPException(status_code=404, detail="نسخه‌ای با این شناسه پیدا نشد")

    if prescription.status == "retrieved":
        return _prescription_evaluation(session, prescription)

    outcome = fetch_tamin_prescription(
        prescription.national_code,
        prescription.tracking_code,
    )
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    prescription.retrieval_message = outcome.message
    if outcome.raw_response is not None:
        prescription.raw_response = outcome.raw_response

    if outcome.status == "success":
        prescription.status = "retrieved"
        prescription.retrieved_at = now
        prescription.patient_name = outcome.patient_name or "نامشخص"
        prescription.prescription_date = outcome.prescription_date or "نامشخص"
        prescription.doctor_name = outcome.doctor_name or "نامشخص"
        prescription.doctor_specialty = outcome.doctor_specialty or "نامشخص"
        prescription.upstream_status = outcome.upstream_status or "نامشخص"
        for item in outcome.items:
            session.add(PrescriptionItem(
                prescription_id=prescription.id,
                drug_code=item.drug_code or "نامشخص",
                drug_name=item.drug_name or "نامشخص",
                quantity=item.quantity,
                is_electronic=item.is_electronic,
                created_at=now,
            ))
    elif outcome.status == "awaiting_manual":
        prescription.status = "awaiting_manual"
    elif outcome.status == "needs_session":
        prescription.status = "needs_session"
    else:
        prescription.status = "retrieval_failed"

    outcome_label = {
        "success": "دریافت‌شده",
        "awaiting_manual": "منتظر ورود دستی",
        "needs_session": "نیازمند نشست معتبر",
        "failed": "خطای دریافت",
    }.get(outcome.status, "ثبت وضعیت")
    audit_service.record_event(
        session,
        "prescription_retrieved",
        description=f"دریافت نسخه شماره {prescription_id}: {outcome_label}",
        **_actor_kwargs(request),
    )
    session.commit()
    evaluation = _prescription_evaluation(session, prescription)
    if outcome.status in {"awaiting_manual", "needs_session", "failed"}:
        _notify_prescription_action(
            request,
            prescription.id,
            PRESCRIPTION_STATUS_LABELS.get(prescription.status,
                                           prescription.status),
        )
    elif outcome.status == "success" and any(
        entry.status == HUMAN_REVIEW for entry in evaluation.items
    ):
        _notify_prescription_action(
            request, prescription.id, STATUS_LABELS[HUMAN_REVIEW]
        )
    return evaluation


@app.put(
    "/api/v1/prescriptions/{prescription_id}/supplementary-contract",
    response_model=PrescriptionEvaluationOut,
    summary="انتخاب یا حذف قرارداد بیمهٔ تکمیلی نسخه",
)
def assign_supplementary_contract(
    prescription_id: int,
    payload: SupplementaryAssignment,
    session: DbSession,
):
    prescription = session.get(Prescription, prescription_id)
    if prescription is None:
        raise HTTPException(status_code=404, detail="نسخه‌ای با این شناسه پیدا نشد")

    if payload.contract_id is not None:
        contract = session.get(SupplementaryContract, payload.contract_id)
        if contract is None:
            raise HTTPException(
                status_code=404,
                detail="قرارداد بیمهٔ تکمیلی با این شناسه پیدا نشد",
            )
    prescription.supplementary_contract_id = payload.contract_id
    session.commit()
    return _prescription_evaluation(session, prescription)


@app.get(
    "/api/v1/supplementary-contracts",
    response_model=list[SupplementaryContractOut],
    summary="فهرست قراردادهای بیمهٔ تکمیلی",
)
def list_supplementary_contracts(session: DbSession):
    rows = session.scalars(
        select(SupplementaryContract).order_by(SupplementaryContract.id)
    ).all()
    return [_contract_out(contract) for contract in rows]


@app.post(
    "/api/v1/supplementary-contracts",
    response_model=SupplementaryContractOut,
    status_code=201,
    summary="ثبت قرارداد بیمهٔ تکمیلی",
)
def create_supplementary_contract(
    payload: SupplementaryContractIn,
    request: Request,
    session: DbSession,
):
    name, insurer, cap, franchise, codes = _normalize_contract_payload(payload)
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    contract = SupplementaryContract(
        name=name,
        insurer=insurer,
        coverage_cap_rial=cap,
        franchise_percent=franchise,
        excluded_drug_codes=json.dumps(codes, ensure_ascii=False),
        created_at=now,
        updated_at=now,
    )
    session.add(contract)
    audit_service.record_event(
        session,
        "contract_created",
        description=f"قرارداد بیمهٔ تکمیلی «{name}» ثبت شد",
        **_actor_kwargs(request),
    )
    session.commit()
    session.refresh(contract)
    return _contract_out(contract)


@app.put(
    "/api/v1/supplementary-contracts/{contract_id}",
    response_model=SupplementaryContractOut,
    summary="ویرایش قرارداد بیمهٔ تکمیلی",
)
def update_supplementary_contract(
    contract_id: int,
    payload: SupplementaryContractIn,
    request: Request,
    session: DbSession,
):
    contract = session.get(SupplementaryContract, contract_id)
    if contract is None:
        raise HTTPException(
            status_code=404,
            detail="قرارداد بیمهٔ تکمیلی با این شناسه پیدا نشد",
        )

    name, insurer, cap, franchise, codes = _normalize_contract_payload(payload)
    contract.name = name
    contract.insurer = insurer
    contract.coverage_cap_rial = cap
    contract.franchise_percent = franchise
    contract.excluded_drug_codes = json.dumps(codes, ensure_ascii=False)
    contract.updated_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    audit_service.record_event(
        session,
        "contract_updated",
        description=f"قرارداد بیمهٔ تکمیلی «{name}» ویرایش شد",
        **_actor_kwargs(request),
    )
    session.commit()
    session.refresh(contract)
    return _contract_out(contract)


@app.get(
    "/api/v1/drugs",
    response_model=DrugSearchResult,
    summary="جست‌وجوی دارو با نام یا کد",
)
def search_drugs(
    session: DbSession,
    q: Annotated[str, Query(min_length=1, description="بخشی از نام دارو یا کد دارو")],
    limit: Annotated[int, Query(ge=1, le=200, description="حداکثر تعداد نتیجه")] = 50,
    offset: Annotated[int, Query(ge=0, description="تعداد نتیجه‌های ردشده")] = 0,
):
    needle = _norm(q)
    like = f"%{needle.lower()}%"
    prefix = f"{needle}%"
    condition = or_(Drug.code == needle, Drug.code.like(prefix),
                    Drug.name_norm.like(like))

    total = session.scalar(select(func.count()).select_from(Drug).where(condition)) or 0
    rows = session.scalars(
        select(Drug)
        .where(condition)
        .order_by(case((Drug.code == needle, 0), else_=1), Drug.code)
        .limit(limit)
        .offset(offset)
    ).all()
    return DrugSearchResult(
        total=total, limit=limit, offset=offset, items=[_drug_out(d) for d in rows]
    )


@app.get(
    "/api/v1/drugs/{code}",
    response_model=DrugDetail,
    summary="جزئیات یک دارو",
)
def get_drug(code: str, session: DbSession):
    drug = session.get(Drug, _norm(code))
    if drug is None:
        raise HTTPException(status_code=404, detail="دارویی با این کد پیدا نشد")

    rows = session.execute(
        select(
            DrugSpecialty.relation,
            Specialty.code,
            Specialty.name,
            DrugSpecialty.status,
            DrugSpecialty.status_date,
        )
        .join(Specialty, Specialty.code == DrugSpecialty.specialty_code)
        .where(DrugSpecialty.drug_code == drug.code)
        .order_by(Specialty.name)
    ).all()
    related = [
        SpecialtyOut(code=r.code, name=r.name, status=r.status,
                     status_date=r.status_date)
        for r in rows if r.relation == "related"
    ]
    non_related = [
        SpecialtyOut(code=r.code, name=r.name, status=r.status,
                     status_date=r.status_date)
        for r in rows if r.relation == "non_related"
    ]
    base = _drug_out(drug)
    return DrugDetail(
        **base.model_dump(),
        specialties_related=related,
        specialties_non_related=non_related,
    )


@app.get(
    "/api/v1/runs/latest",
    response_model=LatestRun,
    summary="خلاصهٔ آخرین اجرای استخراج و کیفیت داده",
)
def latest_run(session: DbSession):
    run = session.scalars(
        select(CrawlRun).order_by(CrawlRun.run_id.desc()).limit(1)
    ).first()
    if run is None:
        raise HTTPException(status_code=404, detail="هنوز هیچ اجرای استخراجی ثبت نشده است")

    scraped = run.scraped_rows or 0
    rows_seen = run.rows_seen if run.rows_seen is not None else scraped
    reported = run.reported_rows
    missing = (reported - rows_seen) if reported is not None else None

    return LatestRun(
        run_id=run.run_id,
        started_at=run.started_at,
        finished_at=run.finished_at,
        source_url=run.source_url,
        page_last_update=run.page_last_update,
        status=run.status or "running",
        reported_rows=reported,
        scraped_rows=scraped,
        rows_seen=rows_seen,
        quality=RunQuality(
            complete=run.status == "ok",
            missing_rows=missing,
            duplicate_rows=run.duplicate_rows or 0,
            conflict_rows=run.conflict_rows or 0,
            note=run.note,
        ),
    )


def _parse_report_date(value: str | None, label: str) -> str | None:
    if value is None or not value.strip():
        return None
    try:
        return date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        raise HTTPException(
            status_code=422,
            detail=f"{label} معتبر نیست؛ قالب YYYY-MM-DD باشد.",
        ) from None


def _sum_decimals_or_none(values: list[Decimal | None]) -> Decimal | None:
    if any(value is None for value in values):
        return None
    total = Decimal("0")
    for value in values:
        total += Decimal(value)
    return total


@app.get(
    "/reports",
    response_class=HTMLResponse,
    summary="صفحهٔ گزارش روزانهٔ نسخه‌ها و سهم بیمار",
)
def reports_page():
    return HTMLResponse(REPORTS_PAGE.read_text(encoding="utf-8"))


@app.get(
    "/api/v1/reports/prescriptions",
    response_model=PrescriptionReportOut,
    summary="گزارش نسخه‌ها و جمع سهم‌های بیمار در بازهٔ تاریخ",
)
def prescriptions_report(
    session: DbSession,
    date_from: Annotated[
        str | None,
        Query(alias="from", description="از تاریخ (YYYY-MM-DD)"),
    ] = None,
    date_to: Annotated[
        str | None,
        Query(alias="to", description="تا تاریخ (YYYY-MM-DD)"),
    ] = None,
    status: Annotated[
        str | None,
        Query(description="فیلتر وضعیت نسخه"),
    ] = None,
    tracking_code: Annotated[
        str | None,
        Query(description="جست‌وجوی جزئی کد رهگیری (ارقام فارسی/عربی هم پذیرفته می‌شود)"),
    ] = None,
):
    return _build_prescription_report(
        session, date_from, date_to, status, tracking_code)


@app.get(
    "/api/v1/reports/prescriptions.csv",
    summary="خروجی CSV گزارش روزانهٔ نسخه‌ها و سهم بیمار (UTF-8 با BOM)",
)
def prescriptions_report_csv(
    session: DbSession,
    date_from: Annotated[
        str | None,
        Query(alias="from", description="از تاریخ (YYYY-MM-DD)"),
    ] = None,
    date_to: Annotated[
        str | None,
        Query(alias="to", description="تا تاریخ (YYYY-MM-DD)"),
    ] = None,
    status: Annotated[
        str | None,
        Query(description="فیلتر وضعیت نسخه"),
    ] = None,
    tracking_code: Annotated[
        str | None,
        Query(description="جست‌وجوی جزئی کد رهگیری (ارقام فارسی/عربی هم پذیرفته می‌شود)"),
    ] = None,
):
    report = _build_prescription_report(
        session, date_from, date_to, status, tracking_code)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([
        "شمارهٔ نسخه",
        "تاریخ ثبت",
        "تعداد اقلام",
        "وضعیت",
        "جمع سهم بیمهٔ پایه",
        "جمع سهم بیمهٔ تکمیلی",
        "سهم نهایی بیمار",
    ])
    for row in report.items:
        writer.writerow([
            row.prescription_id,
            row.created_at,
            row.item_count,
            row.status_label,
            _csv_amount(row.total_base_patient_share_rial),
            _csv_amount(row.total_supplementary_rial),
            _csv_amount(row.total_final_patient_share_rial),
        ])
    payload = ("\ufeff" + buffer.getvalue()).encode("utf-8")
    return Response(
        content=payload,
        media_type="text/csv",
        headers={
            "Content-Disposition":
                'attachment; filename="prescriptions-report.csv"',
        },
    )


def _csv_amount(value: Decimal | None) -> str:
    if value is None:
        return "نامشخص"
    return str(value)


def _build_prescription_report(
    session: Session,
    date_from: str | None,
    date_to: str | None,
    status: str | None,
    tracking_code: str | None = None,
) -> PrescriptionReportOut:
    from_date = _parse_report_date(date_from, "تاریخ شروع")
    to_date = _parse_report_date(date_to, "تاریخ پایان")
    if from_date and to_date and from_date > to_date:
        raise HTTPException(
            status_code=422,
            detail="تاریخ شروع نباید بعد از تاریخ پایان باشد.",
        )

    status_filter = (status or "").strip() or None
    if status_filter is not None and status_filter not in PRESCRIPTION_STATUS_LABELS:
        raise HTTPException(status_code=422,
                            detail="وضعیت انتخاب‌شده معتبر نیست.")

    tracking_filter = normalize_digits(tracking_code or "") or None

    conditions = []
    if from_date:
        conditions.append(Prescription.created_at >= f"{from_date}T00:00:00")
    if to_date:
        next_day = (date.fromisoformat(to_date) + timedelta(days=1)).isoformat()
        conditions.append(Prescription.created_at < f"{next_day}T00:00:00")
    if status_filter is not None:
        conditions.append(Prescription.status == status_filter)
    if tracking_filter is not None:
        escaped = (tracking_filter.replace("\\", "\\\\")
                   .replace("%", "\\%").replace("_", "\\_"))
        conditions.append(
            Prescription.tracking_code.ilike(f"%{escaped}%", escape="\\")
        )

    statement = select(Prescription)
    if conditions:
        statement = statement.where(*conditions)
    statement = statement.order_by(Prescription.created_at.desc(),
                                   Prescription.id.desc())
    prescriptions = list(session.scalars(statement).all())

    rows: list[ReportPrescriptionRow] = []
    for prescription in prescriptions:
        evaluation = _prescription_evaluation(session, prescription)
        totals = evaluation.supplementary_summary
        rows.append(ReportPrescriptionRow(
            prescription_id=prescription.id,
            item_count=len(evaluation.items),
            status=prescription.status,
            status_label=PRESCRIPTION_STATUS_LABELS.get(prescription.status,
                                                        prescription.status),
            created_at=prescription.created_at,
            total_base_patient_share_rial=(
                Decimal(totals.total_base_patient_share_rial)
                if totals.total_base_patient_share_rial is not None else None
            ),
            total_supplementary_rial=(
                Decimal(totals.total_supplementary_rial)
                if totals.total_supplementary_rial is not None else None
            ),
            total_final_patient_share_rial=(
                Decimal(totals.total_final_patient_share_rial)
                if totals.total_final_patient_share_rial is not None else None
            ),
        ))

    summary = ReportSummaryOut(
        prescription_count=len(rows),
        total_base_patient_share_rial=_sum_decimals_or_none(
            [row.total_base_patient_share_rial for row in rows]),
        total_supplementary_rial=_sum_decimals_or_none(
            [row.total_supplementary_rial for row in rows]),
        total_final_patient_share_rial=_sum_decimals_or_none(
            [row.total_final_patient_share_rial for row in rows]),
    )
    return PrescriptionReportOut(
        from_date=from_date,
        to_date=to_date,
        status=status_filter,
        summary=summary,
        items=rows,
    )


@app.get(
    "/dashboard",
    response_class=HTMLResponse,
    summary="صفحهٔ داشبورد آماری نسخه‌ها",
)
def dashboard_page():
    return HTMLResponse(DASHBOARD_PAGE.read_text(encoding="utf-8"))


@app.get(
    "/api/v1/dashboard/summary",
    response_model=DashboardSummaryOut,
    summary="خلاصهٔ آماری نسخه‌ها، اقلام و سهم‌های بیمار در بازهٔ تاریخ",
)
def dashboard_summary(
    session: DbSession,
    date_from: Annotated[
        str | None,
        Query(alias="from", description="از تاریخ (YYYY-MM-DD)"),
    ] = None,
    date_to: Annotated[
        str | None,
        Query(alias="to", description="تا تاریخ (YYYY-MM-DD)"),
    ] = None,
):
    from_date = _parse_report_date(date_from, "تاریخ شروع")
    to_date = _parse_report_date(date_to, "تاریخ پایان")
    if from_date and to_date and from_date > to_date:
        raise HTTPException(
            status_code=422,
            detail="تاریخ شروع نباید بعد از تاریخ پایان باشد.",
        )

    conditions = []
    if from_date:
        conditions.append(Prescription.created_at >= f"{from_date}T00:00:00")
    if to_date:
        next_day = (date.fromisoformat(to_date) + timedelta(days=1)).isoformat()
        conditions.append(Prescription.created_at < f"{next_day}T00:00:00")

    statement = select(Prescription)
    if conditions:
        statement = statement.where(*conditions)
    statements_order = statement.order_by(
        Prescription.created_at.desc(), Prescription.id.desc())
    prescriptions = list(session.scalars(statements_order).all())

    item_count = 0
    human_review_item_count = 0
    rejected_item_count = 0
    final_totals: list[Decimal | None] = []
    supplementary_totals: list[Decimal | None] = []
    daily_counts: dict[str, int] = {}
    drug_counts: dict[str, int] = {}
    drug_names: dict[str, str | None] = {}
    status_counts: dict[str, int] = {}

    for prescription in prescriptions:
        day = (prescription.created_at or "")[:10]
        if day:
            daily_counts[day] = daily_counts.get(day, 0) + 1
        status_counts[prescription.status] = status_counts.get(prescription.status, 0) + 1

        evaluation = _prescription_evaluation(session, prescription)
        for item in evaluation.items:
            item_count += 1
            if item.status == HUMAN_REVIEW:
                human_review_item_count += 1
            elif item.status == REJECTED:
                rejected_item_count += 1
            drug_counts[item.drug_code] = drug_counts.get(item.drug_code, 0) + 1
            if item.drug_name:
                drug_names[item.drug_code] = item.drug_name

        totals = evaluation.supplementary_summary
        final_totals.append(
            Decimal(totals.total_final_patient_share_rial)
            if totals.total_final_patient_share_rial is not None else None
        )
        supplementary_totals.append(
            Decimal(totals.total_supplementary_rial)
            if totals.total_supplementary_rial is not None else None
        )

    daily_trend = [
        DashboardDailyPoint(date=day, count=daily_counts[day])
        for day in sorted(daily_counts)
    ]
    top_drugs = [
        DashboardTopDrug(
            drug_code=code,
            drug_name=drug_names.get(code),
            count=count,
        )
        for code, count in sorted(
            drug_counts.items(), key=lambda pair: (-pair[1], pair[0])
        )[:5]
    ]
    top_statuses = [
        DashboardTopStatus(
            status=status,
            status_label=PRESCRIPTION_STATUS_LABELS.get(status, status),
            count=count,
        )
        for status, count in sorted(
            status_counts.items(), key=lambda pair: (-pair[1], pair[0])
        )[:5]
    ]

    return DashboardSummaryOut(
        from_date=from_date,
        to_date=to_date,
        prescription_count=len(prescriptions),
        item_count=item_count,
        human_review_item_count=human_review_item_count,
        rejected_item_count=rejected_item_count,
        total_final_patient_share_rial=_sum_decimals_or_none(final_totals),
        total_supplementary_rial=_sum_decimals_or_none(supplementary_totals),
        daily_trend=daily_trend,
        top_drugs=top_drugs,
        top_statuses=top_statuses,
    )


@app.get(
    "/audit",
    response_class=HTMLResponse,
    summary="صفحهٔ رویدادهای امنیتی و ممیزی (مسئول فنی)",
)
def audit_page():
    return HTMLResponse(AUDIT_PAGE.read_text(encoding="utf-8"))


@app.get(
    "/api/v1/audit",
    response_model=AuditListOut,
    summary="فهرست رویدادهای امنیتی و ممیزی (فقط مسئول فنی)",
)
def list_audit_events(
    session: DbSession,
    date_from: Annotated[
        str | None,
        Query(alias="from", description="از تاریخ (YYYY-MM-DD)"),
    ] = None,
    date_to: Annotated[
        str | None,
        Query(alias="to", description="تا تاریخ (YYYY-MM-DD)"),
    ] = None,
    username: Annotated[
        str | None,
        Query(description="فیلتر نام کاربری"),
    ] = None,
    event_type: Annotated[
        str | None,
        Query(description="فیلتر نوع رویداد"),
    ] = None,
):
    from_date = _parse_report_date(date_from, "تاریخ شروع")
    to_date = _parse_report_date(date_to, "تاریخ پایان")
    if from_date and to_date and from_date > to_date:
        raise HTTPException(
            status_code=422,
            detail="تاریخ شروع نباید بعد از تاریخ پایان باشد.",
        )

    username_filter = (username or "").strip() or None
    event_filter = (event_type or "").strip() or None
    if (event_filter is not None
            and event_filter not in audit_service.AUDIT_EVENT_TYPES):
        raise HTTPException(status_code=422,
                            detail="نوع رویداد انتخاب‌شده معتبر نیست.")

    conditions = []
    if from_date:
        conditions.append(AuditEvent.created_at >= f"{from_date}T00:00:00")
    if to_date:
        next_day = (date.fromisoformat(to_date) + timedelta(days=1)).isoformat()
        conditions.append(AuditEvent.created_at < f"{next_day}T00:00:00")
    if username_filter is not None:
        conditions.append(AuditEvent.username == username_filter)
    if event_filter is not None:
        conditions.append(AuditEvent.event_type == event_filter)

    statement = select(AuditEvent)
    if conditions:
        statement = statement.where(*conditions)
    statement = statement.order_by(AuditEvent.created_at.desc(),
                                   AuditEvent.id.desc())
    rows = list(session.scalars(statement).all())

    events = [
        AuditEventOut(
            id=row.id,
            created_at=row.created_at,
            username=row.username,
            full_name=row.user_full_name,
            role=row.user_role,
            role_label=(auth_service.role_label(row.user_role)
                        if row.user_role else "—"),
            event_type=row.event_type,
            event_label=audit_service.AUDIT_EVENT_TYPES.get(
                row.event_type, row.event_type),
            description=row.description,
        )
        for row in rows
    ]
    return AuditListOut(
        from_date=from_date,
        to_date=to_date,
        username=username_filter,
        event_type=event_filter,
        events=events,
    )
