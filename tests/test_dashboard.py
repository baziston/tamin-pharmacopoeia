"""تست‌های داشبورد آماری نسخه‌ها و API خلاصهٔ آماری."""
from __future__ import annotations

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
        for code, name, insured, barcode_required in (
            ("01279", "VERAPAMIL 40 mg TABLET", "است", 1),
            ("01280", "VERAPAMIL 2.5 mg INJECTION", "است", 0),
            ("01281", "UNINSURED TEST DRUG", "نیست", 0),
        ):
            session.add(Drug(
                code=code, name=name, insured=insured,
                prescribe_cap="300", prescribe_cap_num=300.0,
                barcode_required=barcode_required, e_prescription_only=0,
                special_disease=0, price_without_subsidy=19437,
                org_share_percent=70.0, gov_subsidy=1563,
                org_accepted_total=21000,
            ))
        session.commit()
    engine.dispose()


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db = tmp_path / "dashboard.db"
    _make_db(db)
    monkeypatch.setenv("TAMIN_DB", str(db))
    return authenticate(TestClient(app), monkeypatch), db


def _new_prescription(c: TestClient, tracking: str) -> int:
    response = c.post("/api/v1/prescriptions", json={
        "national_code": VALID_NATIONAL_CODE, "tracking_code": tracking,
    })
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _add_item(c: TestClient, pid: int, drug_code: str, quantity: str = "1"):
    response = c.post(f"/api/v1/prescriptions/{pid}/items", json={
        "drug_code": drug_code, "quantity": quantity, "is_electronic": True,
    })
    assert response.status_code == 201, response.text
    return response.json()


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


def test_dashboard_page_requires_login_and_layout(client):
    c, _ = client
    anon = TestClient(app)
    page = anon.get("/dashboard", follow_redirects=False)
    assert page.status_code == 303
    assert page.headers["location"] == "/login"
    assert anon.get("/api/v1/dashboard/summary").status_code == 401

    html = c.get("/dashboard").text
    assert 'dir="rtl"' in html and 'lang="fa"' in html
    for label in (
        "داشبورد آماری نسخه‌ها",
        "از تاریخ", "تا تاریخ", "نمایش",
        "تعداد کل نسخه‌ها", "تعداد اقلام",
        "نیازمند بررسی انسانی", "ردشده",
        "جمع سهم نهایی بیمار", "جمع سهم بیمهٔ تکمیلی",
        "روند روزانهٔ نسخه‌ها",
        "پنج داروی پرتکرار", "پنج وضعیت پرتکرار نسخه‌ها",
        "در این بازه دادهای ثبت نشده است",
    ):
        assert label in html
    assert "/api/v1/dashboard/summary" in html
    assert "chart-bars" in html
    assert '<script src="/auth-bar.js"></script>' in html
    assert "کد ملی" not in html
    assert "نام بیمار" not in html
    assert "chart.js" not in html and "cdn" not in html.lower()

    auth_bar = (ROOT / "api" / "static" / "auth_bar.js").read_text(
        encoding="utf-8")
    assert 'href = "/dashboard"' in auth_bar
    assert "داشبورد" in auth_bar


def test_operator_can_view_dashboard(client):
    c, _ = client
    created = c.post("/api/v1/users", json={
        "full_name": "اپراتور داشبورد", "username": "dash_op",
        "role": "operator", "password": "OperatorPass1", "is_active": True,
    })
    assert created.status_code == 201
    operator = TestClient(app)
    login = operator.post("/api/v1/auth/login", json={
        "username": "dash_op", "password": "OperatorPass1"})
    assert login.status_code == 200
    assert operator.get("/dashboard").status_code == 200
    assert operator.get("/api/v1/dashboard/summary").status_code == 200


def test_dashboard_summary_calculates_stats_and_trends(client):
    c, db = client
    p1 = _new_prescription(c, "TRK-DASH-1")
    _add_item(c, p1, "01279", "1")
    _add_item(c, p1, "01280", "1")

    p2 = _new_prescription(c, "TRK-DASH-2")
    contract = c.post("/api/v1/supplementary-contracts", json={
        "name": "قرارداد داشبورد", "insurer": "Rasa TPA",
        "coverage_cap_rial": 500000, "franchise_percent": "30",
        "excluded_drug_codes": [],
    })
    assert contract.status_code == 201
    assigned = c.put(
        f"/api/v1/prescriptions/{p2}/supplementary-contract",
        json={"contract_id": contract.json()["id"]},
    )
    assert assigned.status_code == 200
    _add_item(c, p2, "01281", "1")
    _add_item(c, p2, "01279", "1")

    p3 = _new_prescription(c, "TRK-DASH-3")
    _set_db(db, p1, created_at="2026-01-10T10:00:00+00:00",
            status="pending_retrieval")
    _set_db(db, p2, created_at="2026-01-10T12:00:00+00:00",
            status="awaiting_manual")
    _set_db(db, p3, created_at="2026-01-11T09:00:00+00:00",
            status="retrieved")

    response = c.get("/api/v1/dashboard/summary")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["from_date"] is None and body["to_date"] is None
    assert body["prescription_count"] == 3
    assert body["item_count"] == 4
    assert body["human_review_item_count"] == 2
    assert body["rejected_item_count"] == 1
    assert D(body["total_final_patient_share_rial"]) == Decimal("15160")
    assert D(body["total_supplementary_rial"]) == Decimal("8164")

    assert body["daily_trend"] == [
        {"date": "2026-01-10", "count": 2},
        {"date": "2026-01-11", "count": 1},
    ]

    top_drugs = body["top_drugs"]
    assert top_drugs[0]["drug_code"] == "01279"
    assert top_drugs[0]["drug_name"] == "VERAPAMIL 40 mg TABLET"
    assert top_drugs[0]["count"] == 2
    drug_counts = {row["drug_code"]: row["count"] for row in top_drugs}
    assert drug_counts == {"01279": 2, "01280": 1, "01281": 1}

    status_counts = {row["status"]: row["count"] for row in body["top_statuses"]}
    assert status_counts == {
        "pending_retrieval": 1, "awaiting_manual": 1, "retrieved": 1,
    }
    labels = {row["status"]: row["status_label"] for row in body["top_statuses"]}
    assert labels["awaiting_manual"] == "منتظر ورود دستی"

    text = response.text
    for secret in (
        VALID_NATIONAL_CODE, "TRK-DASH-1", "TRK-DASH-2", "TRK-DASH-3",
        "national_code", "patient_name", "tracking_code",
    ):
        assert secret not in text

    day = c.get("/api/v1/dashboard/summary",
                params={"from": "2026-01-10", "to": "2026-01-10"})
    assert day.status_code == 200
    body = day.json()
    assert body["prescription_count"] == 2
    assert body["item_count"] == 4
    assert body["human_review_item_count"] == 2
    assert body["rejected_item_count"] == 1
    assert D(body["total_final_patient_share_rial"]) == Decimal("15160")
    assert D(body["total_supplementary_rial"]) == Decimal("8164")
    assert body["daily_trend"] == [{"date": "2026-01-10", "count": 2}]
    assert {row["status"]: row["count"] for row in body["top_statuses"]} == {
        "awaiting_manual": 1, "pending_retrieval": 1,
    }

    next_day = c.get("/api/v1/dashboard/summary",
                     params={"from": "2026-01-11"})
    assert next_day.status_code == 200
    body = next_day.json()
    assert body["prescription_count"] == 1
    assert body["item_count"] == 0
    assert body["human_review_item_count"] == 0
    assert body["rejected_item_count"] == 0
    assert D(body["total_final_patient_share_rial"]) == Decimal("0")
    assert D(body["total_supplementary_rial"]) == Decimal("0")
    assert body["daily_trend"] == [{"date": "2026-01-11", "count": 1}]
    assert body["top_drugs"] == []
    assert body["top_statuses"] == [{
        "status": "retrieved", "status_label": "دریافت‌شده", "count": 1,
    }]


def test_dashboard_summary_empty_range(client):
    c, db = client
    pid = _new_prescription(c, "TRK-DASH-OLD")
    _add_item(c, pid, "01279", "1")
    _set_db(db, pid, created_at="2025-01-01T10:00:00+00:00")

    empty = c.get("/api/v1/dashboard/summary",
                  params={"from": "2030-01-01"})
    assert empty.status_code == 200
    body = empty.json()
    assert body["from_date"] == "2030-01-01"
    assert body["to_date"] is None
    assert body["prescription_count"] == 0
    assert body["item_count"] == 0
    assert body["human_review_item_count"] == 0
    assert body["rejected_item_count"] == 0
    assert D(body["total_final_patient_share_rial"]) == Decimal("0")
    assert D(body["total_supplementary_rial"]) == Decimal("0")
    assert body["daily_trend"] == []
    assert body["top_drugs"] == []
    assert body["top_statuses"] == []


def test_dashboard_summary_date_validation(client):
    c, _ = client
    bad_from = c.get("/api/v1/dashboard/summary",
                     params={"from": "2026-13-40"})
    assert bad_from.status_code == 422
    assert "تاریخ شروع" in bad_from.json()["detail"]

    bad_to = c.get("/api/v1/dashboard/summary",
                   params={"to": "not-a-date"})
    assert bad_to.status_code == 422
    assert "تاریخ پایان" in bad_to.json()["detail"]

    reversed_range = c.get("/api/v1/dashboard/summary",
                           params={"from": "2026-02-01", "to": "2026-01-01"})
    assert reversed_range.status_code == 422
    assert "بعد از" in reversed_range.json()["detail"]
