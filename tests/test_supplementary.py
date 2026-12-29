"""تست‌های قرارداد بیمهٔ تکمیلی، سهم تکمیلی و پنل قراردادها."""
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
from finance.supplementary import (  # noqa: E402
    calculate_supplementary,
    calculate_without_contract,
)

VALID_NATIONAL_CODE = "0499370899"


# --------------------------------------------------------------------------- #
# ماژول محاسبات بیمهٔ تکمیلی
# --------------------------------------------------------------------------- #
def test_basic_franchise_and_final_patient_share():
    result = calculate_supplementary(
        [("01279", 5831)], 100000, 30, [], contract_id=1, contract_name="آزمایشی"
    )
    assert result.contract_id == 1
    assert result.contract_name == "آزمایشی"
    assert result.total_base_patient_share_rial == 5831
    # ۵۸۳۱ × ۷۰٪ = ۴۰۸۱٫۷ → ۴۰۸۲
    assert result.total_supplementary_rial == 4082
    assert result.total_final_patient_share_rial == 1749
    assert result.remaining_cap_rial == 100000 - 4082
    line = result.lines[0]
    assert line.excluded is False
    assert line.supplementary_share_rial == 4082
    assert line.final_patient_share_rial == 1749
    assert line.warnings == ()
    assert result.warnings == ()


def test_zero_and_full_franchise():
    zero = calculate_supplementary([("A", 1000)], 5000, 0)
    assert zero.total_supplementary_rial == 1000
    assert zero.total_final_patient_share_rial == 0
    assert zero.remaining_cap_rial == 4000

    full = calculate_supplementary([("A", 1000)], 5000, 100)
    assert full.total_supplementary_rial == 0
    assert full.total_final_patient_share_rial == 1000


def test_franchise_rounds_half_up():
    result = calculate_supplementary([("A", 5)], 1000, 50)
    # ۵ × ۵۰٪ = ۲٫۵ → ۳
    assert result.total_supplementary_rial == 3
    assert result.total_final_patient_share_rial == 2


def test_cap_is_consumed_in_item_order_with_warnings():
    result = calculate_supplementary(
        [("A", 4000), ("B", 3000), ("C", 1000)], 5000, 0
    )
    lines = result.lines
    assert lines[0].supplementary_share_rial == 4000
    assert lines[0].final_patient_share_rial == 0
    assert lines[1].supplementary_share_rial == 1000
    assert lines[1].final_patient_share_rial == 2000
    assert lines[1].warnings
    assert lines[2].supplementary_share_rial == 0
    assert lines[2].final_patient_share_rial == 1000
    assert lines[2].warnings
    assert result.total_base_patient_share_rial == 8000
    assert result.total_supplementary_rial == 5000
    assert result.total_final_patient_share_rial == 3000
    assert result.remaining_cap_rial == 0
    assert len(result.warnings) == 1
    assert "سقف تعهد" in result.warnings[0]


def test_excluded_drug_gets_no_supplementary_share():
    result = calculate_supplementary(
        [("A", 5831), ("B", 1000)], 100000, 0, ["A"]
    )
    first, second = result.lines
    assert first.excluded is True
    assert first.supplementary_share_rial == 0
    assert first.final_patient_share_rial == 5831
    assert first.warnings
    assert second.excluded is False
    assert second.supplementary_share_rial == 1000
    assert second.final_patient_share_rial == 0
    assert result.remaining_cap_rial == 99000
    assert result.total_base_patient_share_rial == 6831
    assert result.total_supplementary_rial == 1000
    assert result.total_final_patient_share_rial == 5831


def test_missing_base_share_makes_totals_unknown():
    result = calculate_supplementary(
        [("A", None), ("B", 1000)], 500, 0
    )
    assert result.lines[0].supplementary_share_rial is None
    assert result.lines[0].final_patient_share_rial is None
    assert result.lines[1].supplementary_share_rial == 500
    assert result.total_base_patient_share_rial is None
    assert result.total_supplementary_rial is None
    assert result.total_final_patient_share_rial is None
    assert any("قابل محاسبه نیست" in w for w in result.warnings)


def test_without_contract_final_is_base_patient_share():
    result = calculate_without_contract([("A", 5831), ("B", 1000)])
    assert result.contract_id is None
    assert result.contract_name is None
    assert result.total_base_patient_share_rial == 6831
    assert result.total_supplementary_rial == 0
    assert result.total_final_patient_share_rial == 6831
    assert all(line.supplementary_share_rial == 0 for line in result.lines)
    assert all(line.excluded is False for line in result.lines)

    missing = calculate_without_contract([("A", None)])
    assert missing.total_final_patient_share_rial is None
    assert missing.warnings


def test_empty_prescription_with_contract():
    result = calculate_supplementary([], 1000, 10)
    assert result.lines == ()
    assert result.total_base_patient_share_rial == 0
    assert result.total_supplementary_rial == 0
    assert result.total_final_patient_share_rial == 0
    assert result.remaining_cap_rial == 1000


@pytest.mark.parametrize("cap,franchise,items", [
    (-1, 0, []),
    (1000, -1, []),
    (1000, 101, []),
    (1000.5, 0, []),
    (1000, 0, [("A", -1)]),
    (None, 0, []),
    (1000, None, []),
])
def test_invalid_inputs_raise_value_error(cap, franchise, items):
    with pytest.raises(ValueError):
        calculate_supplementary(items, cap, franchise)


# --------------------------------------------------------------------------- #
# API قراردادها، انتخاب قرارداد و خروجی نسخه
# --------------------------------------------------------------------------- #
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
    db = tmp_path / "supplementary.db"
    _make_db(db)
    monkeypatch.setenv("TAMIN_DB", str(db))
    return authenticate(TestClient(app), monkeypatch)


def _new_prescription(c):
    r = c.post("/api/v1/prescriptions", json={
        "national_code": VALID_NATIONAL_CODE,
        "tracking_code": "TRK-3001",
    })
    assert r.status_code == 201
    return r.json()["id"]


def _add_item(c, pid, quantity="1"):
    r = c.post(f"/api/v1/prescriptions/{pid}/items", json={
        "drug_code": "01279", "quantity": quantity, "is_electronic": True,
    })
    assert r.status_code == 201
    return r.json()


def _create_contract(c, **overrides):
    payload = {
        "name": "قرارداد آزمایشی",
        "insurer": "Rasa TPA",
        "coverage_cap_rial": 500000,
        "franchise_percent": "30",
        "excluded_drug_codes": [],
    }
    payload.update(overrides)
    r = c.post("/api/v1/supplementary-contracts", json=payload)
    assert r.status_code == 201, r.text
    return r.json()


def test_contracts_create_list_and_update(client):
    created = _create_contract(client, excluded_drug_codes=["۰۱۲۸۰", "01281", " "])
    assert created["name"] == "قرارداد آزمایشی"
    assert created["insurer"] == "Rasa TPA"
    assert created["coverage_cap_rial"] == 500000
    assert created["franchise_percent"] == 30.0
    assert created["excluded_drug_codes"] == ["01280", "01281"]

    listed = client.get("/api/v1/supplementary-contracts").json()
    assert [row["id"] for row in listed] == [created["id"]]

    updated = client.put(f"/api/v1/supplementary-contracts/{created['id']}", json={
        "name": "قرارداد ویرایش‌شده",
        "insurer": "بیمهٔ دی",
        "coverage_cap_rial": 1000000,
        "franchise_percent": "20.5",
        "excluded_drug_codes": ["01279"],
    })
    assert updated.status_code == 200
    body = updated.json()
    assert body["name"] == "قرارداد ویرایش‌شده"
    assert body["insurer"] == "بیمهٔ دی"
    assert body["coverage_cap_rial"] == 1000000
    assert body["franchise_percent"] == 20.5
    assert body["excluded_drug_codes"] == ["01279"]


def test_contract_validation_errors(client):
    base = {
        "name": "x", "insurer": "y", "coverage_cap_rial": 1000,
        "franchise_percent": "10", "excluded_drug_codes": [],
    }
    bad = [
        {**base, "name": " "},
        {**base, "insurer": ""},
        {**base, "coverage_cap_rial": -1},
        {**base, "franchise_percent": "150"},
        {**base, "franchise_percent": "-1"},
        {**base, "excluded_drug_codes": ["x" * 65]},
    ]
    for payload in bad:
        r = client.post("/api/v1/supplementary-contracts", json=payload)
        assert r.status_code == 422

    nope = client.put("/api/v1/supplementary-contracts/999", json=base)
    assert nope.status_code == 404


def test_no_contract_evaluation_shows_base_patient_as_final(client):
    pid = _new_prescription(client)
    item = _add_item(client, pid)
    assert item["supplementary"]["supplementary_share_rial"] == 0
    assert item["supplementary"]["final_patient_share_rial"] == 5831

    evaluation = client.get(f"/api/v1/prescriptions/{pid}/evaluation").json()
    summary = evaluation["supplementary_summary"]
    assert summary["contract_id"] is None
    assert summary["total_base_patient_share_rial"] == 5831
    assert summary["total_supplementary_rial"] == 0
    assert summary["total_final_patient_share_rial"] == 5831


def test_assign_contract_calculates_supplementary_and_final_share(client):
    pid = _new_prescription(client)
    _add_item(client, pid)
    contract = _create_contract(client, coverage_cap_rial=10000,
                                franchise_percent="30")

    r = client.put(f"/api/v1/prescriptions/{pid}/supplementary-contract",
                   json={"contract_id": contract["id"]})
    assert r.status_code == 200
    body = r.json()
    summary = body["supplementary_summary"]
    assert summary["contract_id"] == contract["id"]
    assert summary["contract_name"] == "قرارداد آزمایشی"
    assert summary["coverage_cap_rial"] == 10000
    assert summary["franchise_percent"] == 30.0
    assert summary["total_base_patient_share_rial"] == 5831
    assert summary["total_supplementary_rial"] == 4082
    assert summary["total_final_patient_share_rial"] == 1749
    assert summary["remaining_cap_rial"] == 5918

    item = body["items"][0]
    assert item["supplementary"]["base_patient_share_rial"] == 5831
    assert item["supplementary"]["supplementary_share_rial"] == 4082
    assert item["supplementary"]["final_patient_share_rial"] == 1749
    assert item["supplementary"]["excluded"] is False

    # حذف قرارداد از نسخه
    removed = client.put(
        f"/api/v1/prescriptions/{pid}/supplementary-contract",
        json={"contract_id": None},
    )
    assert removed.status_code == 200
    removed_summary = removed.json()["supplementary_summary"]
    assert removed_summary["contract_id"] is None
    assert removed_summary["total_final_patient_share_rial"] == 5831


def test_exclusion_and_cap_in_api_evaluation(client):
    excluded = _create_contract(client, name="با استثنا",
                                excluded_drug_codes=["01279"])
    pid = _new_prescription(client)
    _add_item(client, pid)
    r = client.put(f"/api/v1/prescriptions/{pid}/supplementary-contract",
                   json={"contract_id": excluded["id"]})
    assert r.status_code == 200
    body = r.json()
    item = body["items"][0]
    assert item["supplementary"]["excluded"] is True
    assert item["supplementary"]["supplementary_share_rial"] == 0
    assert item["supplementary"]["final_patient_share_rial"] == 5831
    assert body["supplementary_summary"]["total_final_patient_share_rial"] == 5831

    capped = _create_contract(client, name="با سقف",
                              coverage_cap_rial=5000, franchise_percent="0")
    pid2 = _new_prescription(client)
    _add_item(client, pid2)
    _add_item(client, pid2)
    r = client.put(f"/api/v1/prescriptions/{pid2}/supplementary-contract",
                   json={"contract_id": capped["id"]})
    assert r.status_code == 200
    body = r.json()
    first, second = body["items"]
    assert first["supplementary"]["supplementary_share_rial"] == 5000
    assert first["supplementary"]["final_patient_share_rial"] == 831
    assert second["supplementary"]["supplementary_share_rial"] == 0
    assert second["supplementary"]["final_patient_share_rial"] == 5831
    summary = body["supplementary_summary"]
    assert summary["total_base_patient_share_rial"] == 11662
    assert summary["total_supplementary_rial"] == 5000
    assert summary["total_final_patient_share_rial"] == 6662
    assert summary["remaining_cap_rial"] == 0
    assert any("سقف تعهد" in w for w in summary["warnings"])


def test_assign_validation_errors(client):
    pid = _new_prescription(client)
    assert client.put(
        f"/api/v1/prescriptions/{pid}/supplementary-contract",
        json={"contract_id": 999},
    ).status_code == 404
    assert client.put(
        "/api/v1/prescriptions/999/supplementary-contract",
        json={"contract_id": None},
    ).status_code == 404


def test_contracts_panel_page_is_persian_rtl(client):
    r = client.get("/contracts")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    html = r.text
    assert 'dir="rtl"' in html and 'lang="fa"' in html
    assert "قراردادهای بیمهٔ تکمیلی" in html
    assert "سقف تعهد" in html
    assert "فرانشیز" in html
    assert "مستثنا" in html
    assert "/api/v1/supplementary-contracts" in html
    assert "Rasa TPA" in html and "بیمهٔ دی" in html
    assert "ویرایش" in html

    root = client.get("/").json()
    assert root["قراردادهای بیمهٔ تکمیلی"] == "/contracts"


def test_prescription_page_shows_final_patient_share_section(client):
    pid = _new_prescription(client)
    html = client.get(f"/prescriptions/{pid}").text
    assert "بیمهٔ تکمیلی و سهم نهایی بیمار" in html
    assert "قرارداد-select" in html or "contract-select" in html
    assert "سهم نهایی بیمار" in html
    assert "سهم بیمهٔ تکمیلی" in html
    assert "/contracts" in html
