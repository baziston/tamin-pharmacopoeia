"""تست‌های محاسبهٔ سهم بیمهٔ پایه (Decimal) و خروجی آن در API و صفحهٔ نسخه."""
from __future__ import annotations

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
from auth_utils import authenticate  # noqa: E402

from api.main import app  # noqa: E402
from db.models import Base, Drug  # noqa: E402
from finance.base_insurance import (  # noqa: E402
    calculate_base_insurance,
    round_rial,
)

VALID_NATIONAL_CODE = "0499370899"


# --------------------------------------------------------------------------- #
# ماژول محاسبات مالی
# --------------------------------------------------------------------------- #
def test_basic_calculation_matches_formula_and_rounds_half_up():
    result = calculate_base_insurance(19437, 70.0, 21000, 1)
    assert result.total_rial == 21000
    # ۱۹۴۳۷ × ۷۰٪ = ۱۳۶۰۵٫۹ → ۱۳۶۰۶ با ROUND_HALF_UP
    assert result.org_share_rial == 13606
    # یارانه = ۲۱۰۰۰ − ۱۹۴۳۷
    assert result.subsidy_rial == 1563
    # سهم بیمار = باقیمانده تا جمع سه سهم برابر مبلغ کل بماند
    assert result.patient_share_rial == 5831
    assert (result.org_share_rial + result.subsidy_rial
            + result.patient_share_rial) == result.total_rial
    assert result.warnings == ()


def test_quantity_multiplies_all_components():
    result = calculate_base_insurance(19437, 70.0, 21000, 3)
    assert result.quantity == Decimal("3")
    assert result.total_rial == 63000
    assert result.org_share_rial == 40818  # ۴۰۸۱۷٫۷ → ۴۰۸۱۸
    assert result.subsidy_rial == 4689
    assert result.patient_share_rial == 17493
    assert (result.org_share_rial + result.subsidy_rial
            + result.patient_share_rial) == result.total_rial


def test_rounding_rule_half_up_is_explicit():
    assert round_rial(Decimal("2.5")) == 3
    assert round_rial(Decimal("2.4999")) == 2
    assert round_rial(Decimal("2.4")) == 2

    result = calculate_base_insurance(5, 50, 5, 1)
    assert result.org_share_rial == 3
    assert result.subsidy_rial == 0
    assert result.patient_share_rial == 2


def test_fractional_quantity_rounds_each_component_and_keeps_sum():
    result = calculate_base_insurance(10, 50, 15, Decimal("0.1"))
    assert result.total_rial == 2   # ۱٫۵ → ۲
    assert result.subsidy_rial == 1  # ۰٫۵ → ۱
    assert result.org_share_rial == 1  # ۰٫۵ → ۱
    assert result.patient_share_rial == 0
    assert (result.org_share_rial + result.subsidy_rial
            + result.patient_share_rial) == result.total_rial


def test_decimal_avoids_float_drift():
    result = calculate_base_insurance(3, 10, 4, 1)
    # ۳ × ۱۰٪ = ۰٫۳ → ۰
    assert result.org_share_rial == 0
    assert result.subsidy_rial == 1
    assert result.total_rial == 4
    assert result.patient_share_rial == 3
    # در float مقدار 1.005 * 100 برابر 100.49999999999999 می‌شود؛ Decimal درست گرد می‌کند.
    assert round_rial(Decimal("1.005") * 100) == 101


def test_zero_subsidy_when_accepted_equals_price():
    result = calculate_base_insurance(1000, 70, 1000, 2)
    assert result.total_rial == 2000
    assert result.subsidy_rial == 0
    assert result.org_share_rial == 1400
    assert result.patient_share_rial == 600
    assert result.warnings == ()


def test_zero_percent_patient_pays_full_price_minus_subsidy():
    result = calculate_base_insurance(1000, 0, 1100, 1)
    assert result.org_share_rial == 0
    assert result.subsidy_rial == 100
    assert result.patient_share_rial == 1000
    assert result.total_rial == 1100


def test_accepted_below_price_warns_and_sets_subsidy_zero():
    result = calculate_base_insurance(100, 40, 80, 1)
    assert result.total_rial == 80
    assert result.subsidy_rial == 0
    assert result.org_share_rial == 40
    assert result.patient_share_rial == 40
    assert len(result.warnings) == 1
    assert "کمتر از قیمت بدون یارانه" in result.warnings[0]


def test_org_share_is_capped_at_total_with_warning():
    result = calculate_base_insurance(100, 100, 50, 1)
    assert result.total_rial == 50
    assert result.subsidy_rial == 0
    assert result.org_share_rial == 50
    assert result.patient_share_rial == 0
    assert len(result.warnings) == 2


@pytest.mark.parametrize("price,pct,accepted,qty", [
    (0, 70, 0, 1),
    (19437, 70, 21000, 1),
    (19437, 70, 21000, 3),
    (10000, 60, 12000, Decimal("2.5")),
    (999, 33.33, 1200, 7),
    (500, 0, 500, 4),
    (500, 100, 700, 1),
])
def test_components_always_sum_to_total_and_are_nonnegative(price, pct, accepted, qty):
    result = calculate_base_insurance(price, pct, accepted, qty)
    assert result.total_rial >= 0
    assert result.org_share_rial >= 0
    assert result.subsidy_rial >= 0
    assert result.patient_share_rial >= 0
    assert (result.org_share_rial + result.subsidy_rial
            + result.patient_share_rial) == result.total_rial


@pytest.mark.parametrize("price,pct,accepted,qty", [
    (-1, 70, 100, 1),
    (100, -1, 100, 1),
    (100, 101, 100, 1),
    (100, 70, -1, 1),
    (100, 70, 100, 0),
    (100, 70, 100, -2),
    (None, 70, 100, 1),
    (100, None, 100, 1),
    (100, 70, None, 1),
    (100, 70, 100, None),
    ("abc", 70, 100, 1),
    (float("nan"), 70, 100, 1),
    (True, 70, 100, 1),
])
def test_invalid_inputs_raise_value_error(price, pct, accepted, qty):
    with pytest.raises(ValueError):
        calculate_base_insurance(price, pct, accepted, qty)


# --------------------------------------------------------------------------- #
# API نسخه و صفحهٔ نسخه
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
        session.add(Drug(
            code="01281", name="TEST NO PERCENT", insured="است",
            prescribe_cap="100", prescribe_cap_num=100.0,
            barcode_required=0, e_prescription_only=0, special_disease=0,
            price_without_subsidy=1000, org_share_percent=None,
            gov_subsidy=200, org_accepted_total=1200,
        ))
        session.commit()
    engine.dispose()


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db = tmp_path / "finance.db"
    _make_db(db)
    monkeypatch.setenv("TAMIN_DB", str(db))
    return authenticate(TestClient(app), monkeypatch)


def _new_prescription(c):
    r = c.post("/api/v1/prescriptions", json={
        "national_code": VALID_NATIONAL_CODE,
        "tracking_code": "TRK-2001",
    })
    assert r.status_code == 201
    return r.json()["id"]


def test_api_item_returns_base_insurance_in_rial(client):
    pid = _new_prescription(client)
    r = client.post(f"/api/v1/prescriptions/{pid}/items", json={
        "drug_code": "01279", "quantity": "1", "is_electronic": True,
    })
    assert r.status_code == 201
    item = r.json()
    bi = item["base_insurance"]
    assert bi["calculable"] is True
    assert bi["quantity"] == 1.0
    assert bi["total_rial"] == 21000
    assert bi["org_share_rial"] == 13606
    assert bi["subsidy_rial"] == 1563
    assert bi["patient_share_rial"] == 5831
    assert bi["warnings"] == []
    assert (bi["org_share_rial"] + bi["subsidy_rial"]
            + bi["patient_share_rial"]) == bi["total_rial"]

    evaluation = client.get(f"/api/v1/prescriptions/{pid}/evaluation")
    assert evaluation.status_code == 200
    ev_item = evaluation.json()["items"][0]
    assert ev_item["base_insurance"] == bi


def test_api_quantity_scales_financials(client):
    pid = _new_prescription(client)
    r = client.post(f"/api/v1/prescriptions/{pid}/items", json={
        "drug_code": "01279", "quantity": "3",
    })
    assert r.status_code == 201
    bi = r.json()["base_insurance"]
    assert bi["total_rial"] == 63000
    assert bi["org_share_rial"] == 40818
    assert bi["subsidy_rial"] == 4689
    assert bi["patient_share_rial"] == 17493


def test_api_missing_data_marks_not_calculable_with_warnings(client):
    pid = _new_prescription(client)
    assert client.post(f"/api/v1/prescriptions/{pid}/items", json={
        "drug_code": "01281", "quantity": "1",
    }).status_code == 201

    r = client.get(f"/api/v1/prescriptions/{pid}/evaluation")
    assert r.status_code == 200
    bi = r.json()["items"][0]["base_insurance"]
    assert bi["calculable"] is False
    assert bi["total_rial"] is None
    assert bi["org_share_rial"] is None
    assert bi["subsidy_rial"] is None
    assert bi["patient_share_rial"] is None
    assert any("درصد سهم سازمان" in w for w in bi["warnings"])


def test_api_missing_quantity_or_unknown_drug_not_calculable(client):
    pid = _new_prescription(client)
    assert client.post(f"/api/v1/prescriptions/{pid}/items", json={
        "drug_code": "01279",
    }).status_code == 201
    assert client.post(f"/api/v1/prescriptions/{pid}/items", json={
        "drug_code": "99999", "quantity": "1",
    }).status_code == 201

    items = client.get(f"/api/v1/prescriptions/{pid}/evaluation").json()["items"]
    no_qty = items[0]["base_insurance"]
    assert no_qty["calculable"] is False
    assert any("تعداد/مقدار" in w for w in no_qty["warnings"])

    unknown = items[1]["base_insurance"]
    assert unknown["calculable"] is False
    assert any("پیدا نشد" in w for w in unknown["warnings"])


def test_prescription_page_shows_base_insurance_section(client):
    pid = _new_prescription(client)
    r = client.get(f"/prescriptions/{pid}")
    assert r.status_code == 200
    html = r.text
    assert "محاسبهٔ سهم بیمهٔ پایه" in html
    assert "مبلغ کل" in html
    assert "سهم سازمان" in html
    assert "یارانه" in html
    assert "سهم بیمار" in html
    assert "ریال" in html
