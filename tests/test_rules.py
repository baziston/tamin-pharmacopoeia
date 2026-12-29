"""تست‌های موتور قوانین نسخه و API/صفحهٔ بررسی اقلام."""
from __future__ import annotations

import json
import sqlite3
import sys
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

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
from rules.engine import (  # noqa: E402
    CHECK_TYPES,
    CONFIRMED,
    HUMAN_REVIEW,
    INSUFFICIENT_INFO,
    NOT_EVALUABLE,
    REJECTED,
    STATUS_LABELS,
    RuleData,
    active_rules,
    aggregate_status,
    evaluate_item,
)
from rules.seed import DEFAULT_RULES  # noqa: E402

TODAY = "2026-06-01"
VALID_NATIONAL_CODE = "0499370899"


def default_rules() -> list[RuleData]:
    return [
        RuleData(
            code=spec["code"],
            version=1,
            check_type=spec["check_type"],
            source=spec["source"],
            valid_from="2026-01-01",
            valid_until=None,
            condition=json.dumps(spec["condition"], ensure_ascii=False),
            message=spec["message"],
        )
        for spec in DEFAULT_RULES
    ]


def make_drug(**overrides):
    data = {
        "code": "01279",
        "name": "داروی آزمایشی",
        "barcode_required": False,
        "e_prescription_only": False,
        "prescribe_cap": "300",
        "prescribe_cap_num": 300.0,
        "special_disease": False,
        "insured": "است",
    }
    data.update(overrides)
    return SimpleNamespace(**data)


def make_item(**overrides):
    data = {
        "drug_code": "01279",
        "quantity": Decimal("10"),
        "is_electronic": None,
    }
    data.update(overrides)
    return SimpleNamespace(**data)


def checks_by_type(results):
    return {r.check_type: r for r in results}


# --------------------------------------------------------------------------- #
# موتور قوانین — واحد
# --------------------------------------------------------------------------- #
def test_all_five_statuses_have_persian_labels():
    assert STATUS_LABELS == {
        CONFIRMED: "تأییدشده",
        REJECTED: "ردشده",
        HUMAN_REVIEW: "نیازمند بررسی انسانی",
        INSUFFICIENT_INFO: "اطلاعات ناکافی",
        NOT_EVALUABLE: "غیرقابل بررسی",
    }
    assert len(CHECK_TYPES) == 5


def test_normal_drug_all_checks_confirmed():
    results = evaluate_item(make_drug(), make_item(), default_rules(), TODAY)
    assert [r.check_type for r in results] == list(CHECK_TYPES)
    assert all(r.status == CONFIRMED for r in results)
    assert aggregate_status(results) == CONFIRMED
    assert all(r.status_label == "تأییدشده" for r in results)


def test_barcode_required_needs_human_review():
    results = checks_by_type(evaluate_item(
        make_drug(barcode_required=True), make_item(), default_rules(), TODAY))
    r = results["barcode_required"]
    assert r.status == HUMAN_REVIEW
    assert r.status_label == "نیازمند بررسی انسانی"
    assert "بارکد" in r.message
    assert r.rule_code == "RX-BARCODE-REQUIRED"


def test_electronic_only_rejects_paper_prescription():
    results = checks_by_type(evaluate_item(
        make_drug(e_prescription_only=True),
        make_item(is_electronic=False),
        default_rules(), TODAY))
    r = results["e_prescription_only"]
    assert r.status == REJECTED
    assert "الکترونیک" in r.message


def test_electronic_only_unknown_item_flag_is_insufficient():
    results = checks_by_type(evaluate_item(
        make_drug(e_prescription_only=True),
        make_item(is_electronic=None),
        default_rules(), TODAY))
    assert results["e_prescription_only"].status == INSUFFICIENT_INFO


def test_electronic_only_with_electronic_flag_is_confirmed():
    results = checks_by_type(evaluate_item(
        make_drug(e_prescription_only=True),
        make_item(is_electronic=True),
        default_rules(), TODAY))
    assert results["e_prescription_only"].status == CONFIRMED


def test_prescribe_cap_over_limit_is_rejected():
    results = checks_by_type(evaluate_item(
        make_drug(prescribe_cap_num=300.0),
        make_item(quantity=Decimal("301")),
        default_rules(), TODAY))
    r = results["prescribe_cap"]
    assert r.status == REJECTED
    assert "301" in r.message and "300" in r.message


def test_prescribe_cap_at_limit_is_confirmed():
    results = checks_by_type(evaluate_item(
        make_drug(prescribe_cap_num=300.0),
        make_item(quantity=Decimal("300")),
        default_rules(), TODAY))
    assert results["prescribe_cap"].status == CONFIRMED


def test_prescribe_cap_missing_quantity_or_cap_is_insufficient():
    no_qty = checks_by_type(evaluate_item(
        make_drug(), make_item(quantity=None), default_rules(), TODAY))
    assert no_qty["prescribe_cap"].status == INSUFFICIENT_INFO

    no_cap = checks_by_type(evaluate_item(
        make_drug(prescribe_cap_num=None), make_item(), default_rules(), TODAY))
    assert no_cap["prescribe_cap"].status == INSUFFICIENT_INFO


def test_special_disease_flag():
    flagged = checks_by_type(evaluate_item(
        make_drug(special_disease=True), make_item(), default_rules(), TODAY))
    assert flagged["special_disease"].status == HUMAN_REVIEW

    unknown = checks_by_type(evaluate_item(
        make_drug(special_disease=None), make_item(), default_rules(), TODAY))
    assert unknown["special_disease"].status == INSUFFICIENT_INFO


@pytest.mark.parametrize("insured,expected", [
    ("است", CONFIRMED),
    ("نیست", REJECTED),
    ("صرفا مشمول یارانه دولت", HUMAN_REVIEW),
    (None, INSUFFICIENT_INFO),
    ("مقدار ناشناخته", NOT_EVALUABLE),
])
def test_insurance_status_mapping(insured, expected):
    results = checks_by_type(evaluate_item(
        make_drug(insured=insured), make_item(), default_rules(), TODAY))
    assert results["insurance"].status == expected


def test_no_active_rules_all_not_evaluable():
    results = evaluate_item(make_drug(), make_item(), [], TODAY)
    assert len(results) == 5
    assert all(r.status == NOT_EVALUABLE for r in results)
    assert all(r.status_label == "غیرقابل بررسی" for r in results)
    assert aggregate_status(results) == NOT_EVALUABLE


def test_drug_not_in_pharmacopoeia_is_insufficient():
    results = evaluate_item(None, make_item(drug_code="99999"),
                            default_rules(), TODAY)
    assert all(r.status == INSUFFICIENT_INFO for r in results)
    assert "99999" in results[0].message


def test_malformed_or_unsupported_condition_is_not_evaluable():
    bad = RuleData(
        code="BAD", version=1, check_type="barcode_required",
        source="x", valid_from="2026-01-01", valid_until=None,
        condition="{not json", message="x",
    )
    results = checks_by_type(evaluate_item(
        make_drug(), make_item(), [bad], TODAY))
    assert results["barcode_required"].status == NOT_EVALUABLE

    unsupported = RuleData(
        code="BAD2", version=1, check_type="barcode_required",
        source="x", valid_from="2026-01-01", valid_until=None,
        condition=json.dumps({"type": "unknown_type"}), message="x",
    )
    results = checks_by_type(evaluate_item(
        make_drug(), make_item(), [unsupported], TODAY))
    assert results["barcode_required"].status == NOT_EVALUABLE


def test_rule_versions_and_validity_dates():
    v1 = RuleData(
        code="R1", version=1, check_type="barcode_required",
        source="x", valid_from="2026-01-01", valid_until="2026-03-01",
        condition="{}", message="نسخه ۱",
    )
    v2 = RuleData(
        code="R1", version=2, check_type="barcode_required",
        source="x", valid_from="2026-03-02", valid_until=None,
        condition="{}", message="نسخه ۲",
    )
    assert [r.version for r in active_rules([v1, v2], "2026-02-01")] == [1]
    assert [r.version for r in active_rules([v1, v2], "2026-06-01")] == [2]
    assert active_rules([v1, v2], "2025-12-31") == []

    both_valid = RuleData(
        code="R1", version=3, check_type="barcode_required",
        source="x", valid_from="2026-01-01", valid_until=None,
        condition="{}", message="نسخه ۳",
    )
    assert [r.version for r in active_rules([v1, both_valid], "2026-02-01")] == [3]


def test_aggregate_status_uses_worst_result():
    results = evaluate_item(
        make_drug(barcode_required=True), make_item(), default_rules(), TODAY)
    assert aggregate_status(results) == HUMAN_REVIEW

    results = evaluate_item(
        make_drug(e_prescription_only=True),
        make_item(is_electronic=False), default_rules(), TODAY)
    assert aggregate_status(results) == REJECTED


# --------------------------------------------------------------------------- #
# API و صفحهٔ نسخه
# --------------------------------------------------------------------------- #
def _make_db(db: Path) -> None:
    engine = create_engine(f"sqlite:///{db}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Drug(
            code="01279", name="VERAPAMIL 40 mg TABLET", insured="است",
            prescribe_cap="300", prescribe_cap_num=300.0,
            barcode_required=0, e_prescription_only=0, special_disease=0,
        ))
        session.add(Drug(
            code="01280", name="VERAPAMIL INJECTION", insured="نیست",
            prescribe_cap="10", prescribe_cap_num=10.0,
            barcode_required=1, e_prescription_only=1, special_disease=1,
        ))
        session.commit()
    engine.dispose()


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db = tmp_path / "rules.db"
    _make_db(db)
    monkeypatch.setenv("TAMIN_DB", str(db))
    return authenticate(TestClient(app), monkeypatch), db


def _new_prescription(c):
    r = c.post("/api/v1/prescriptions", json={
        "national_code": VALID_NATIONAL_CODE,
        "tracking_code": "TRK-1001",
    })
    assert r.status_code == 201
    return r.json()["id"]


def test_rules_endpoint_lists_seeded_default_rules(client):
    c, _ = client
    r = c.get("/api/v1/rules")
    assert r.status_code == 200
    rules = r.json()
    assert {rule["check_type"] for rule in rules} == set(CHECK_TYPES)
    assert all(rule["version"] == 1 for rule in rules)
    assert all(rule["active"] is True for rule in rules)
    assert all(rule["source"] and rule["message"] for rule in rules)
    assert all(isinstance(rule["condition"], dict) for rule in rules)


def test_add_item_confirmed_and_evaluation_endpoint(client):
    c, _ = client
    pid = _new_prescription(c)

    r = c.post(f"/api/v1/prescriptions/{pid}/items", json={
        "drug_code": "۰۱۲۷۹", "quantity": "10", "is_electronic": True,
    })
    assert r.status_code == 201
    item = r.json()
    assert item["drug_code"] == "01279"
    assert item["drug_name"] == "VERAPAMIL 40 mg TABLET"
    assert item["status"] == CONFIRMED
    assert item["status_label"] == "تأییدشده"
    assert len(item["checks"]) == 5
    assert all(ch["status"] == CONFIRMED for ch in item["checks"])

    evaluation = c.get(f"/api/v1/prescriptions/{pid}/evaluation")
    assert evaluation.status_code == 200
    body = evaluation.json()
    assert body["prescription_id"] == pid
    assert body["status_label"] == "در انتظار دریافت"
    assert len(body["items"]) == 1
    assert body["items"][0]["id"] == item["id"]


def test_add_item_with_violations_reports_all_statuses(client):
    c, _ = client
    pid = _new_prescription(c)

    r = c.post(f"/api/v1/prescriptions/{pid}/items", json={
        "drug_code": "01280", "quantity": "11", "is_electronic": False,
    })
    assert r.status_code == 201
    item = r.json()
    checks = {ch["check_type"]: ch for ch in item["checks"]}
    assert checks["barcode_required"]["status"] == HUMAN_REVIEW
    assert checks["e_prescription_only"]["status"] == REJECTED
    assert checks["prescribe_cap"]["status"] == REJECTED
    assert checks["special_disease"]["status"] == HUMAN_REVIEW
    assert checks["insurance"]["status"] == REJECTED
    assert item["status"] == REJECTED
    assert item["status_label"] == "ردشده"


def test_add_item_with_unknown_flag_is_insufficient_info(client):
    c, _ = client
    pid = _new_prescription(c)

    r = c.post(f"/api/v1/prescriptions/{pid}/items", json={
        "drug_code": "01280", "quantity": "2",
    })
    assert r.status_code == 201
    item = r.json()
    checks = {ch["check_type"]: ch for ch in item["checks"]}
    assert checks["e_prescription_only"]["status"] == INSUFFICIENT_INFO
    assert checks["barcode_required"]["status"] == HUMAN_REVIEW
    assert item["status"] == REJECTED


def test_add_item_with_unknown_drug_code_is_insufficient_info(client):
    c, _ = client
    pid = _new_prescription(c)

    r = c.post(f"/api/v1/prescriptions/{pid}/items", json={
        "drug_code": "99999", "quantity": "1",
    })
    assert r.status_code == 201
    item = r.json()
    assert item["drug_name"] is None
    assert item["status"] == INSUFFICIENT_INFO
    assert all(ch["status"] == INSUFFICIENT_INFO for ch in item["checks"])
    assert "99999" in item["checks"][0]["message"]


def test_add_item_validation_errors(client):
    c, _ = client
    pid = _new_prescription(c)

    r = c.post("/api/v1/prescriptions/999/items", json={"drug_code": "01279"})
    assert r.status_code == 404

    r = c.post(f"/api/v1/prescriptions/{pid}/items", json={"drug_code": "  "})
    assert r.status_code == 422
    assert "کد دارو" in r.json()["detail"]

    r = c.post(f"/api/v1/prescriptions/{pid}/items",
               json={"drug_code": "01279", "quantity": 0})
    assert r.status_code == 422

    r = c.get("/api/v1/prescriptions/999/evaluation")
    assert r.status_code == 404


def test_prescription_page_is_persian_rtl(client):
    c, _ = client
    pid = _new_prescription(c)
    r = c.get(f"/prescriptions/{pid}")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    html = r.text
    assert 'dir="rtl"' in html and 'lang="fa"' in html
    assert "نتیجهٔ بررسی قوانین" in html
    assert "کد دارو" in html
    assert "تأییدشده" in html and "ردشده" in html and "نیازمند بررسی انسانی" in html
    assert "اطلاعات ناکافی" in html and "غیرقابل بررسی" in html
    assert f"/api/v1/prescriptions/" in html

    assert c.get("/prescriptions/999").status_code == 404


def test_newer_rule_version_overrides_older(client):
    c, db = client
    assert c.get("/api/v1/rules").status_code == 200

    con = sqlite3.connect(db)
    con.execute(
        "INSERT INTO rule (code, version, check_type, source, valid_from,"
        " valid_until, condition, message, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (
            "RX-BARCODE-REQUIRED", 2, "barcode_required", "منبع آزمایشی",
            "2020-01-01", None,
            json.dumps({"type": "flag", "field": "barcode_required",
                        "equals": False, "outcome": "rejected"},
                       ensure_ascii=False),
            "نسخهٔ دوم قانون بارکد", "2026-01-01T00:00:00+00:00",
        ),
    )
    con.commit()
    con.close()

    rules = c.get("/api/v1/rules").json()
    barcode_rules = [r for r in rules if r["code"] == "RX-BARCODE-REQUIRED"]
    assert [(r["version"], r["active"]) for r in barcode_rules] == [
        (1, False), (2, True),
    ]

    pid = _new_prescription(c)
    r = c.post(f"/api/v1/prescriptions/{pid}/items",
               json={"drug_code": "01279", "quantity": "1"})
    assert r.status_code == 201
    barcode = {ch["check_type"]: ch for ch in r.json()["checks"]}["barcode_required"]
    assert barcode["status"] == REJECTED
    assert barcode["rule_version"] == 2
    assert barcode["message"] == "نسخهٔ دوم قانون بارکد"
