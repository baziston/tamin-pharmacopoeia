"""تست‌های گزارش روزانهٔ نسخه‌ها و سهم بیمار."""
from __future__ import annotations

import csv
import io
import sqlite3
import sys
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from api.main import app  # noqa: E402
from auth_utils import authenticate  # noqa: E402
from db.models import Base, Drug  # noqa: E402

VALID_NATIONAL_CODE = "0499370899"


def D(value) -> Decimal:
    return Decimal(str(value))


def _make_db(db: Path) -> None:
    engine = create_engine(f"sqlite:///{db}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Drug(
            code="01279", name="VERAPAMIL 40 mg TABLET", insured="است",
            prescribe_cap="300", prescribe_cap_num=300.0,
            barcode_required=0, e_prescription_only=0, special_disease=0,
            price_without_subsidy=19437, org_share_percent=70.0,
            gov_subsidy=1563, org_accepted_total=21000,
        ))
        session.commit()
    engine.dispose()


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db = tmp_path / "reports.db"
    _make_db(db)
    monkeypatch.setenv("TAMIN_DB", str(db))
    return authenticate(TestClient(app), monkeypatch), db


def _new_prescription(c, tracking):
    r = c.post("/api/v1/prescriptions", json={
        "national_code": VALID_NATIONAL_CODE,
        "tracking_code": tracking,
    })
    assert r.status_code == 201
    return r.json()["id"]


def _add_item(c, pid, quantity="1"):
    r = c.post(f"/api/v1/prescriptions/{pid}/items", json={
        "drug_code": "01279", "quantity": quantity, "is_electronic": True,
    })
    assert r.status_code == 201
    return r.json()


def _set_db(db, pid, *, created_at=None, status=None):
    con = sqlite3.connect(db)
    if created_at is not None:
        con.execute("UPDATE prescription SET created_at=? WHERE id=?",
                    (created_at, pid))
    if status is not None:
        con.execute("UPDATE prescription SET status=? WHERE id=?",
                    (status, pid))
    con.commit()
    con.close()


def test_reports_page_requires_login_and_layout(client):
    c, _ = client
    anon = TestClient(app)
    r = anon.get("/reports", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login"
    assert anon.get("/api/v1/reports/prescriptions").status_code == 401
    assert anon.get("/api/v1/reports/prescriptions.csv").status_code == 401

    html = c.get("/reports").text
    assert 'dir="rtl"' in html and 'lang="fa"' in html
    for label in (
        "گزارش روزانهٔ نسخه‌ها و سهم بیمار",
        "از تاریخ", "تا تاریخ", "وضعیت", "کد رهگیری", "نمایش گزارش",
        "دریافت CSV",
        "تعداد نسخه‌ها", "جمع سهم نهایی بیمار", "جمع سهم تکمیلی",
        "جمع سهم بیمار بیمهٔ پایه", "جمع سهم بیمهٔ تکمیلی",
        "سهم نهایی بیمار", "موردی در این بازه نبود",
    ):
        assert label in html
    assert 'id="tracking_code"' in html
    assert "/api/v1/reports/prescriptions" in html
    assert "/api/v1/reports/prescriptions.csv" in html
    assert "tracking_code" in html
    assert "/prescriptions/" in html
    assert '<script src="/auth-bar.js"></script>' in html
    assert "کد ملی" not in html


def test_report_api_calculates_decimal_totals_and_filters(client):
    c, db = client
    p1 = _new_prescription(c, "TRK-REP-1")
    _add_item(c, p1, "1")

    p2 = _new_prescription(c, "TRK-REP-2")
    _add_item(c, p2, "3")
    contract = c.post("/api/v1/supplementary-contracts", json={
        "name": "قرارداد گزارش", "insurer": "Rasa TPA",
        "coverage_cap_rial": 500000, "franchise_percent": "30",
        "excluded_drug_codes": [],
    })
    assert contract.status_code == 201
    assigned = c.put(
        f"/api/v1/prescriptions/{p2}/supplementary-contract",
        json={"contract_id": contract.json()["id"]},
    )
    assert assigned.status_code == 200

    _set_db(db, p1, created_at="2026-01-10T10:00:00+00:00")
    _set_db(db, p2, created_at="2026-01-11T10:00:00+00:00")

    all_report = c.get("/api/v1/reports/prescriptions")
    assert all_report.status_code == 200, all_report.text
    body = all_report.json()
    assert body["from_date"] is None and body["to_date"] is None
    assert body["status"] is None
    assert [row["prescription_id"] for row in body["items"]] == [p2, p1]
    assert "national_code" not in body["items"][0]

    row2, row1 = body["items"]
    assert row2["item_count"] == 1
    assert row2["status"] == "pending_retrieval"
    assert row2["status_label"] == "در انتظار دریافت"
    assert D(row2["total_base_patient_share_rial"]) == Decimal("17493")
    assert D(row2["total_supplementary_rial"]) == Decimal("12245")
    assert D(row2["total_final_patient_share_rial"]) == Decimal("5248")

    assert row1["item_count"] == 1
    assert D(row1["total_base_patient_share_rial"]) == Decimal("5831")
    assert D(row1["total_supplementary_rial"]) == Decimal("0")
    assert D(row1["total_final_patient_share_rial"]) == Decimal("5831")

    summary = body["summary"]
    assert summary["prescription_count"] == 2
    assert D(summary["total_base_patient_share_rial"]) == Decimal("23324")
    assert D(summary["total_supplementary_rial"]) == Decimal("12245")
    assert D(summary["total_final_patient_share_rial"]) == Decimal("11079")

    # فیلتر بازهٔ تاریخ (شامل هر دو سر بازه)
    ranged = c.get("/api/v1/reports/prescriptions",
                   params={"from": "2026-01-10", "to": "2026-01-11"})
    assert ranged.status_code == 200
    assert [r["prescription_id"] for r in ranged.json()["items"]] == [p2, p1]

    day = c.get("/api/v1/reports/prescriptions",
                params={"from": "2026-01-10", "to": "2026-01-10"})
    assert [r["prescription_id"] for r in day.json()["items"]] == [p1]
    assert day.json()["summary"]["prescription_count"] == 1
    assert D(day.json()["summary"]["total_final_patient_share_rial"]) == Decimal("5831")

    open_start = c.get("/api/v1/reports/prescriptions",
                       params={"to": "2026-01-10"})
    assert [r["prescription_id"] for r in open_start.json()["items"]] == [p1]

    open_end = c.get("/api/v1/reports/prescriptions",
                     params={"from": "2026-01-11"})
    assert [r["prescription_id"] for r in open_end.json()["items"]] == [p2]

    empty = c.get("/api/v1/reports/prescriptions",
                  params={"from": "2030-01-01"})
    assert empty.status_code == 200
    assert empty.json()["items"] == []
    assert empty.json()["summary"]["prescription_count"] == 0
    assert D(empty.json()["summary"]["total_final_patient_share_rial"]) == Decimal("0")

    # فیلتر وضعیت
    _set_db(db, p2, status="awaiting_manual")
    waiting = c.get("/api/v1/reports/prescriptions",
                    params={"status": "awaiting_manual"})
    assert waiting.status_code == 200
    assert [r["prescription_id"] for r in waiting.json()["items"]] == [p2]
    assert waiting.json()["items"][0]["status_label"] == "منتظر ورود دستی"

    retrieved = c.get("/api/v1/reports/prescriptions",
                      params={"status": "retrieved"})
    assert retrieved.json()["items"] == []


def test_report_api_date_and_status_validation(client):
    c, _ = client
    bad_from = c.get("/api/v1/reports/prescriptions",
                     params={"from": "2026-13-40"})
    assert bad_from.status_code == 422
    assert "تاریخ شروع" in bad_from.json()["detail"]

    bad_to = c.get("/api/v1/reports/prescriptions",
                   params={"to": "not-a-date"})
    assert bad_to.status_code == 422
    assert "تاریخ پایان" in bad_to.json()["detail"]

    reversed_range = c.get("/api/v1/reports/prescriptions",
                           params={"from": "2026-02-01", "to": "2026-01-01"})
    assert reversed_range.status_code == 422
    assert "بعد از" in reversed_range.json()["detail"]

    bad_status = c.get("/api/v1/reports/prescriptions",
                       params={"status": "unknown"})
    assert bad_status.status_code == 422
    assert "وضعیت" in bad_status.json()["detail"]


def test_report_handles_prescription_without_items(client):
    c, _ = client
    pid = _new_prescription(c, "TRK-EMPTY-RX")
    body = c.get("/api/v1/reports/prescriptions").json()
    row = next(r for r in body["items"] if r["prescription_id"] == pid)
    assert row["item_count"] == 0
    assert D(row["total_base_patient_share_rial"]) == Decimal("0")
    assert D(row["total_supplementary_rial"]) == Decimal("0")
    assert D(row["total_final_patient_share_rial"]) == Decimal("0")


def test_operator_can_view_reports(client):
    c, _ = client
    created = c.post("/api/v1/users", json={
        "full_name": "اپراتور گزارش", "username": "report_op",
        "role": "operator", "password": "OperatorPass1", "is_active": True,
    })
    assert created.status_code == 201
    operator = TestClient(app)
    login = operator.post("/api/v1/auth/login", json={
        "username": "report_op", "password": "OperatorPass1"})
    assert login.status_code == 200
    assert operator.get("/reports").status_code == 200
    assert operator.get("/api/v1/reports/prescriptions").status_code == 200
    assert operator.get("/api/v1/reports/prescriptions.csv").status_code == 200


def test_report_csv_download_has_bom_headers_and_safe_columns(client):
    c, db = client
    p1 = _new_prescription(c, "TRK-CSV-1")
    _add_item(c, p1, "1")
    p2 = _new_prescription(c, "TRK-CSV-2")
    _add_item(c, p2, "3")
    p3 = _new_prescription(c, "TRK-CSV-3")
    missing_item = c.post(f"/api/v1/prescriptions/{p3}/items", json={
        "drug_code": "99999", "quantity": "1", "is_electronic": True,
    })
    assert missing_item.status_code == 201
    contract = c.post("/api/v1/supplementary-contracts", json={
        "name": "قرارداد CSV", "insurer": "Rasa TPA",
        "coverage_cap_rial": 500000, "franchise_percent": "30",
        "excluded_drug_codes": [],
    })
    assert contract.status_code == 201
    assigned = c.put(
        f"/api/v1/prescriptions/{p2}/supplementary-contract",
        json={"contract_id": contract.json()["id"]},
    )
    assert assigned.status_code == 200

    _set_db(db, p1, created_at="2026-01-10T10:00:00+00:00")
    _set_db(db, p2, created_at="2026-01-11T10:00:00+00:00")
    _set_db(db, p3, created_at="2026-01-12T10:00:00+00:00")

    response = c.get("/api/v1/reports/prescriptions.csv")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    disposition = response.headers["content-disposition"]
    assert "attachment" in disposition and ".csv" in disposition
    assert response.content.startswith(b"\xef\xbb\xbf")

    text = response.content.decode("utf-8-sig")
    assert VALID_NATIONAL_CODE not in text
    for tracking in ("TRK-CSV-1", "TRK-CSV-2", "TRK-CSV-3"):
        assert tracking not in text

    rows = list(csv.reader(io.StringIO(text)))
    assert rows[0] == [
        "شمارهٔ نسخه", "تاریخ ثبت", "تعداد اقلام", "وضعیت",
        "جمع سهم بیمهٔ پایه", "جمع سهم بیمهٔ تکمیلی", "سهم نهایی بیمار",
    ]
    by_id = {row[0]: row for row in rows[1:]}
    assert list(by_id) == [str(p3), str(p2), str(p1)]

    row3 = by_id[str(p3)]
    assert row3[1] == "2026-01-12T10:00:00+00:00"
    assert row3[2] == "1"
    assert row3[3] == "در انتظار دریافت"
    assert row3[4:] == ["نامشخص", "نامشخص", "نامشخص"]

    row2 = by_id[str(p2)]
    assert row2[2] == "1"
    assert row2[3] == "در انتظار دریافت"
    assert D(row2[4]) == Decimal("17493")
    assert D(row2[5]) == Decimal("12245")
    assert D(row2[6]) == Decimal("5248")

    row1 = by_id[str(p1)]
    assert row1[1] == "2026-01-10T10:00:00+00:00"
    assert D(row1[4]) == Decimal("5831")
    assert D(row1[5]) == Decimal("0")
    assert D(row1[6]) == Decimal("5831")


def test_report_csv_applies_filters_and_validates_like_report(client):
    c, db = client
    p1 = _new_prescription(c, "TRK-CSV-F1")
    p2 = _new_prescription(c, "TRK-CSV-F2")
    _set_db(db, p1, created_at="2026-01-10T10:00:00+00:00",
            status="pending_retrieval")
    _set_db(db, p2, created_at="2026-01-11T10:00:00+00:00",
            status="awaiting_manual")

    ranged = c.get("/api/v1/reports/prescriptions.csv",
                   params={"from": "2026-01-11", "to": "2026-01-11"})
    assert ranged.status_code == 200
    rows = list(csv.reader(io.StringIO(ranged.content.decode("utf-8-sig"))))
    assert [row[0] for row in rows[1:]] == [str(p2)]

    by_status = c.get("/api/v1/reports/prescriptions.csv",
                      params={"status": "awaiting_manual"})
    assert by_status.status_code == 200
    rows = list(csv.reader(io.StringIO(by_status.content.decode("utf-8-sig"))))
    assert [row[0] for row in rows[1:]] == [str(p2)]

    empty = c.get("/api/v1/reports/prescriptions.csv",
                  params={"from": "2030-01-01"})
    assert empty.status_code == 200
    rows = list(csv.reader(io.StringIO(empty.content.decode("utf-8-sig"))))
    assert rows == [[
        "شمارهٔ نسخه", "تاریخ ثبت", "تعداد اقلام", "وضعیت",
        "جمع سهم بیمهٔ پایه", "جمع سهم بیمهٔ تکمیلی", "سهم نهایی بیمار",
    ]]

    for params, part in (
        ({"from": "2026-13-40"}, "تاریخ شروع"),
        ({"to": "not-a-date"}, "تاریخ پایان"),
        ({"from": "2026-02-01", "to": "2026-01-01"}, "بعد از"),
        ({"status": "unknown"}, "وضعیت"),
    ):
        bad = c.get("/api/v1/reports/prescriptions.csv", params=params)
        assert bad.status_code == 422
        assert part in bad.json()["detail"]


def test_report_tracking_code_search_partial_persian_and_filters(client):
    c, db = client
    p1 = _new_prescription(c, "TRK-ALPHA-123")
    p2 = _new_prescription(c, "TRK-BETA-456")
    p3 = _new_prescription(c, "۱۲۳۴۵۶")
    _set_db(db, p1, created_at="2026-01-10T10:00:00+00:00",
            status="awaiting_manual")
    _set_db(db, p2, created_at="2026-01-11T10:00:00+00:00",
            status="retrieved")
    _set_db(db, p3, created_at="2026-01-12T10:00:00+00:00",
            status="pending_retrieval")

    partial = c.get("/api/v1/reports/prescriptions",
                    params={"tracking_code": "ALPHA"})
    assert partial.status_code == 200
    body = partial.json()
    assert [row["prescription_id"] for row in body["items"]] == [p1]
    assert "national_code" not in body["items"][0]

    lower = c.get("/api/v1/reports/prescriptions",
                  params={"tracking_code": "alpha"})
    assert [row["prescription_id"] for row in lower.json()["items"]] == [p1]

    persian = c.get("/api/v1/reports/prescriptions",
                    params={"tracking_code": "۴۵۶"})
    assert [row["prescription_id"] for row in persian.json()["items"]] == [p3]

    no_result = c.get("/api/v1/reports/prescriptions",
                      params={"tracking_code": "NOPE"})
    assert no_result.status_code == 200
    assert no_result.json()["items"] == []
    assert no_result.json()["summary"]["prescription_count"] == 0

    combined_date = c.get("/api/v1/reports/prescriptions", params={
        "tracking_code": "TRK-",
        "from": "2026-01-10", "to": "2026-01-10",
    })
    assert [row["prescription_id"] for row in combined_date.json()["items"]] == [p1]

    combined_status = c.get("/api/v1/reports/prescriptions", params={
        "tracking_code": "TRK-", "status": "retrieved",
    })
    assert [row["prescription_id"] for row in combined_status.json()["items"]] == [p2]

    combined_empty = c.get("/api/v1/reports/prescriptions", params={
        "tracking_code": "TRK-", "status": "retrieved",
        "from": "2026-01-10", "to": "2026-01-10",
    })
    assert combined_empty.json()["items"] == []

    csv_response = c.get("/api/v1/reports/prescriptions.csv",
                         params={"tracking_code": "ALPHA"})
    assert csv_response.status_code == 200
    csv_text = csv_response.content.decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(csv_text)))
    assert [row[0] for row in rows[1:]] == [str(p1)]
    assert VALID_NATIONAL_CODE not in csv_text


def test_report_tracking_code_escapes_like_wildcards(client):
    c, _ = client
    p1 = _new_prescription(c, "TRK-PLAIN-1")
    p2 = _new_prescription(c, "TRK%PERCENT-2")

    percent = c.get("/api/v1/reports/prescriptions",
                    params={"tracking_code": "%"})
    assert percent.status_code == 200
    assert [row["prescription_id"] for row in percent.json()["items"]] == [p2]

    plain = c.get("/api/v1/reports/prescriptions",
                  params={"tracking_code": "TRK-"})
    assert [row["prescription_id"] for row in plain.json()["items"]] == [p1]
