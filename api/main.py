"""سرویس FastAPI فارماکوپهٔ تأمین اجتماعی.

اجرا (توسعه):   uvicorn api.main:app --reload
اجرا (Docker):  docker compose up --build  →  http://localhost:8000/docs
"""
from __future__ import annotations

import sqlite3
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

from .db import connect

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


def get_db():
    con = connect()
    try:
        yield con
    finally:
        con.close()


Db = Annotated[sqlite3.Connection, Depends(get_db)]


def _col(row: sqlite3.Row, name: str, default=None):
    return row[name] if name in row.keys() else default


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
# تبدیل ردیف‌ها
# --------------------------------------------------------------------------- #
def _drug_out(row: sqlite3.Row) -> DrugOut:
    return DrugOut(
        code=row["code"],
        name=row["name"],
        shape=_col(row, "shape"),
        insured=_col(row, "insured"),
        hospital_only=_bool(_col(row, "hospital_only")),
        office_presence=_bool(_col(row, "office_presence")),
        dossier_required=_bool(_col(row, "dossier_required")),
        prescribe_cap=_col(row, "prescribe_cap"),
        prescribe_cap_num=_col(row, "prescribe_cap_num"),
        special_disease=_bool(_col(row, "special_disease")),
        barcode_required=_bool(_col(row, "barcode_required")),
        e_prescription_only=_bool(_col(row, "e_prescription_only")),
        price_without_subsidy_rial=_col(row, "price_without_subsidy"),
        org_share_percent=_col(row, "org_share_percent"),
        gov_subsidy_rial=_col(row, "gov_subsidy"),
        org_accepted_total_rial=_col(row, "org_accepted_total"),
        updated_at=_col(row, "updated_at"),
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
    con: Db,
    q: Annotated[str, Query(min_length=1, description="بخشی از نام دارو یا کد دارو")],
    limit: Annotated[int, Query(ge=1, le=200, description="حداکثر تعداد نتیجه")] = 50,
    offset: Annotated[int, Query(ge=0, description="تعداد نتیجه‌های ردشده")] = 0,
):
    needle = _norm(q)
    like = f"%{needle.lower()}%"
    prefix = f"{needle}%"
    where = "(code = ? OR code LIKE ? OR name_norm LIKE ?)"
    params = (needle, prefix, like)

    total = con.execute(f"SELECT COUNT(*) FROM drug WHERE {where}", params).fetchone()[0]
    rows = con.execute(
        f"SELECT * FROM drug WHERE {where} "
        "ORDER BY CASE WHEN code = ? THEN 0 ELSE 1 END, code LIMIT ? OFFSET ?",
        (*params, needle, limit, offset),
    ).fetchall()
    return DrugSearchResult(
        total=total, limit=limit, offset=offset, items=[_drug_out(r) for r in rows]
    )


@app.get(
    "/api/v1/drugs/{code}",
    response_model=DrugDetail,
    summary="جزئیات یک دارو",
)
def get_drug(code: str, con: Db):
    row = con.execute("SELECT * FROM drug WHERE code = ?", (_norm(code),)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="دارویی با این کد پیدا نشد")

    specs = con.execute(
        """SELECT ds.relation, s.code, s.name, ds.status, ds.status_date
           FROM drug_specialty ds
           JOIN specialty s ON s.code = ds.specialty_code
           WHERE ds.drug_code = ?
           ORDER BY s.name""",
        (row["code"],),
    ).fetchall()
    related = [
        SpecialtyOut(code=r["code"], name=r["name"], status=r["status"],
                     status_date=r["status_date"])
        for r in specs if r["relation"] == "related"
    ]
    non_related = [
        SpecialtyOut(code=r["code"], name=r["name"], status=r["status"],
                     status_date=r["status_date"])
        for r in specs if r["relation"] == "non_related"
    ]
    base = _drug_out(row)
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
def latest_run(con: Db):
    row = con.execute("SELECT * FROM crawl_run ORDER BY run_id DESC LIMIT 1").fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="هنوز هیچ اجرای استخراجی ثبت نشده است")

    reported = _col(row, "reported_rows")
    scraped = _col(row, "scraped_rows", 0) or 0
    rows_seen = _col(row, "rows_seen")
    if rows_seen is None:
        rows_seen = scraped
    missing = (reported - rows_seen) if reported is not None else None

    return LatestRun(
        run_id=row["run_id"],
        started_at=row["started_at"],
        finished_at=_col(row, "finished_at"),
        source_url=row["source_url"],
        page_last_update=_col(row, "page_last_update"),
        status=_col(row, "status", "running"),
        reported_rows=reported,
        scraped_rows=scraped,
        rows_seen=rows_seen,
        quality=RunQuality(
            complete=_col(row, "status") == "ok",
            missing_rows=missing,
            duplicate_rows=_col(row, "duplicate_rows", 0) or 0,
            conflict_rows=_col(row, "conflict_rows", 0) or 0,
            note=_col(row, "note"),
        ),
    )
