"""سرویس FastAPI فارماکوپهٔ تأمین اجتماعی.

پایگاه داده با SQLAlchemy خوانده می‌شود؛ در docker-compose به PostgreSQL وصل
است (DATABASE_URL) و در نبود آن همان SQLite محلی (data/tamin.db) به کار می‌رود.

اجرا (توسعه):   uvicorn api.main:app --reload
اجرا (Docker):  docker compose up --build  →  http://localhost:8000/docs
"""
from __future__ import annotations

from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session

from db.models import CrawlRun, Drug, DrugSpecialty, Specialty
from db.session import get_session

# ارقام فارسی/عربی و حرف عربی «ي» برای جست‌وجو یکدست می‌شوند.
_FA_TRANS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩ي", "01234567890123456789ی")


def _norm(text: str) -> str:
    return (text or "").translate(_FA_TRANS).strip()


app = FastAPI(
    title="فارماکوپهٔ تأمین اجتماعی — API",
    description=(
        "سرویس خواندن فارماکوپهٔ دارویی معاونت درمان سازمان تأمین اجتماعی. "
        "همهٔ مبلغ‌ها به **ریال** است."
    ),
    version="1.0.0",
)

DbSession = Annotated[Session, Depends(get_session)]


def _bool(value):
    return None if value is None else bool(value)


# --------------------------------------------------------------------------- #
# مدل‌های پاسخ
# --------------------------------------------------------------------------- #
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


# --------------------------------------------------------------------------- #
# مسیرها
# --------------------------------------------------------------------------- #
@app.get("/", summary="راهنمای سرویس")
def root():
    return {
        "سرویس": "فارماکوپهٔ تأمین اجتماعی",
        "مستندات": "/docs",
        "جست‌وجوی دارو": "/api/v1/drugs?q=verapamil",
        "آخرین اجرا": "/api/v1/runs/latest",
    }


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
