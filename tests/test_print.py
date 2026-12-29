"""تست‌های صفحهٔ چاپ‌پذیر خلاصهٔ نسخه."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from auth_utils import authenticate  # noqa: E402

from api.main import app  # noqa: E402
from db.models import Base, Drug  # noqa: E402

VALID_NATIONAL_CODE = "0499370899"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db = tmp_path / "print.db"
    engine = create_engine(f"sqlite:///{db}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Drug(
            code="01279", name="VERAPAMIL 40 mg TABLET",
            name_norm="verapamil 40 mg tablet", insured="است",
            prescribe_cap="300", prescribe_cap_num=300.0,
            barcode_required=0, e_prescription_only=0, special_disease=0,
            price_without_subsidy=19437, org_share_percent=70.0,
            gov_subsidy=1563, org_accepted_total=21000,
        ))
        session.commit()
    engine.dispose()
    monkeypatch.setenv("TAMIN_DB", str(db))
    return authenticate(TestClient(app), monkeypatch)


def _new_prescription(c: TestClient) -> dict:
    r = c.post("/api/v1/prescriptions", json={
        "national_code": VALID_NATIONAL_CODE,
        "tracking_code": "TRK-PRINT-1",
    })
    assert r.status_code == 201
    return r.json()


def test_print_page_is_persian_rtl_and_printable(client):
    created = _new_prescription(client)
    pid = created["id"]
    r = client.get(f"/prescriptions/{pid}/print")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    html = r.text
    assert 'dir="rtl"' in html and 'lang="fa"' in html
    for text in (
        "خلاصهٔ نسخه", "شمارهٔ نسخه", "کد رهگیری", "تاریخ ثبت",
        "نام دارو", "کد", "تعداد", "سهم بیمهٔ پایه",
        "سهم بیمهٔ تکمیلی", "سهم نهایی بیمار",
        "هشدارها و موارد نیازمند بررسی انسانی", "زمان چاپ",
    ):
        assert text in html
    assert "window.print()" in html
    assert "@media print" in html
    assert ".no-print { display: none !important; }" in html
    assert "@page" in html and "A4" in html
    assert "/api/v1/prescriptions/" in html
    assert "beforeprint" in html
    assert 'class="toolbar no-print"' in html


def test_print_page_missing_prescription_returns_404(client):
    assert client.get("/prescriptions/999/print").status_code == 404


def test_evaluation_includes_created_at_and_print_fields(client):
    created = _new_prescription(client)
    pid = created["id"]
    item = client.post(f"/api/v1/prescriptions/{pid}/items", json={
        "drug_code": "01279", "quantity": "1", "is_electronic": True,
    })
    assert item.status_code == 201
    body = client.get(f"/api/v1/prescriptions/{pid}/evaluation").json()
    assert body["created_at"] == created["created_at"]
    assert body["tracking_code"] == "TRK-PRINT-1"
    assert body["supplementary_summary"]["total_final_patient_share_rial"] == 5831
    row = body["items"][0]
    assert row["drug_name"] == "VERAPAMIL 40 mg TABLET"
    assert row["base_insurance"]["patient_share_rial"] == 5831
    assert row["supplementary"]["supplementary_share_rial"] == 0
    assert row["supplementary"]["final_patient_share_rial"] == 5831


def test_prescription_page_links_to_print_page(client):
    pid = _new_prescription(client)["id"]
    html = client.get(f"/prescriptions/{pid}").text
    assert 'id="print-link"' in html
    assert '"/prescriptions/" + prescriptionId + "/print"' in html
