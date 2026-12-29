"""تست‌های ثبت و تغییر تصمیم انسانی برای اقلام نسخه."""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from api.main import app  # noqa: E402
from auth_utils import (  # noqa: E402
    TEST_ADMIN_FULL_NAME,
    TEST_ADMIN_PASSWORD,
    TEST_ADMIN_USERNAME,
    authenticate,
)
from db.models import Base, Drug  # noqa: E402

VALID_NATIONAL_CODE = "0499370899"


def _make_db(db: Path) -> None:
    engine = create_engine(f"sqlite:///{db}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Drug(
            code="01279", name="VERAPAMIL 40 mg TABLET", insured="است",
            prescribe_cap="300", prescribe_cap_num=300.0,
            barcode_required=1, e_prescription_only=0, special_disease=0,
            price_without_subsidy=19437, org_share_percent=70.0,
            gov_subsidy=1563, org_accepted_total=21000,
        ))
        session.commit()
    engine.dispose()


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db = tmp_path / "decisions.db"
    _make_db(db)
    monkeypatch.setenv("TAMIN_DB", str(db))
    return authenticate(TestClient(app), monkeypatch), db


def _new_prescription(c, tracking="TRK-DECISION-1"):
    r = c.post("/api/v1/prescriptions", json={
        "national_code": VALID_NATIONAL_CODE,
        "tracking_code": tracking,
    })
    assert r.status_code == 201
    return r.json()["id"]


def _add_item(c, pid):
    r = c.post(f"/api/v1/prescriptions/{pid}/items", json={
        "drug_code": "01279", "quantity": "1", "is_electronic": True,
    })
    assert r.status_code == 201
    return r.json()


def test_decision_is_saved_returned_and_latest_changes(client):
    c, db = client
    pid = _new_prescription(c)
    item = _add_item(c, pid)
    assert item["decision"] is None

    # قلم دوم برای اطمینان از مستقل بودن تصمیم‌ها
    second = _add_item(c, pid)
    assert second["decision"] is None

    r = c.post(f"/api/v1/prescriptions/{pid}/items/{item['id']}/decision", json={
        "decision": "approved",
        "reason": "بررسی بیمه انجام شد",
    })
    assert r.status_code == 200, r.text
    body = r.json()
    decided = {row["id"]: row for row in body["items"]}[item["id"]]["decision"]
    assert decided["decision"] == "approved"
    assert decided["decision_label"] == "تأییدشده"
    assert decided["reason"] == "بررسی بیمه انجام شد"
    assert decided["decided_by_name"] == TEST_ADMIN_FULL_NAME
    assert decided["decided_by_username"] == TEST_ADMIN_USERNAME
    assert decided["decided_by_user_id"] is not None
    assert decided["decided_at"]
    assert {row["id"]: row for row in body["items"]}[second["id"]]["decision"] is None

    evaluation = c.get(f"/api/v1/prescriptions/{pid}/evaluation")
    assert evaluation.status_code == 200
    loaded = {row["id"]: row for row in evaluation.json()["items"]}
    assert loaded[item["id"]]["decision"]["decision"] == "approved"

    con = sqlite3.connect(db)
    rows = con.execute(
        "SELECT prescription_item_id, decision, reason, decided_by_user_id,"
        " decided_by_name, decided_by_username, decided_at"
        " FROM prescription_item_decision ORDER BY id"
    ).fetchall()
    con.close()
    assert len(rows) == 1
    assert rows[0][0] == item["id"]
    assert rows[0][1] == "approved"
    assert rows[0][2] == "بررسی بیمه انجام شد"
    assert rows[0][3] is not None
    assert rows[0][4] == TEST_ADMIN_FULL_NAME
    assert rows[0][5] == TEST_ADMIN_USERNAME
    assert rows[0][6]

    # تغییر تصمیم مجاز است و آخرین تصمیم برگردانده می‌شود
    changed = c.post(f"/api/v1/prescriptions/{pid}/items/{item['id']}/decision", json={
        "decision": "rejected",
        "reason": "   ",
    })
    assert changed.status_code == 200
    changed_item = {row["id"]: row for row in changed.json()["items"]}[item["id"]]
    assert changed_item["decision"]["decision"] == "rejected"
    assert changed_item["decision"]["decision_label"] == "ردشده"
    assert changed_item["decision"]["reason"] is None

    con = sqlite3.connect(db)
    history = con.execute(
        "SELECT decision, reason FROM prescription_item_decision"
        " WHERE prescription_item_id=? ORDER BY id", (item["id"],)).fetchall()
    con.close()
    assert history == [
        ("approved", "بررسی بیمه انجام شد"),
        ("rejected", None),
    ]

    # ارسال بدون علت هم مجاز است
    again = c.post(f"/api/v1/prescriptions/{pid}/items/{item['id']}/decision", json={
        "decision": "approved",
    })
    assert again.status_code == 200
    latest = {row["id"]: row for row in again.json()["items"]}[item["id"]]
    assert latest["decision"]["decision"] == "approved"
    assert latest["decision"]["reason"] is None


def test_decision_validation_errors_and_ownership(client):
    c, db = client
    pid = _new_prescription(c)
    item = _add_item(c, pid)

    bad_decision = c.post(
        f"/api/v1/prescriptions/{pid}/items/{item['id']}/decision",
        json={"decision": "maybe", "reason": "x"})
    assert bad_decision.status_code == 422
    assert "تصمیم" in bad_decision.json()["detail"]

    long_reason = c.post(
        f"/api/v1/prescriptions/{pid}/items/{item['id']}/decision",
        json={"decision": "approved", "reason": "x" * 1001})
    assert long_reason.status_code == 422
    assert "بیش از حد" in long_reason.json()["detail"]

    missing_item = c.post(
        f"/api/v1/prescriptions/{pid}/items/999/decision",
        json={"decision": "approved"})
    assert missing_item.status_code == 404

    pid2 = _new_prescription(c, tracking="TRK-DECISION-2")
    other_item = _add_item(c, pid2)
    wrong_prescription = c.post(
        f"/api/v1/prescriptions/{pid}/items/{other_item['id']}/decision",
        json={"decision": "approved"})
    assert wrong_prescription.status_code == 404

    missing_prescription = c.post(
        "/api/v1/prescriptions/999/items/1/decision",
        json={"decision": "approved"})
    assert missing_prescription.status_code == 404

    con = sqlite3.connect(db)
    assert con.execute(
        "SELECT COUNT(*) FROM prescription_item_decision").fetchone()[0] == 0
    con.close()

    # بدون ورود، درخواست رد می‌شود
    anon = TestClient(app)
    r = anon.post(f"/api/v1/prescriptions/{pid}/items/{item['id']}/decision",
                  json={"decision": "approved"})
    assert r.status_code == 401


def test_operator_can_record_decision_with_own_identity(client):
    c, _ = client
    admin = c
    created_user = admin.post("/api/v1/users", json={
        "full_name": "اپراتور تصمیم‌گیر",
        "username": "decider_op",
        "role": "operator",
        "password": "OperatorPass1",
        "is_active": True,
    })
    assert created_user.status_code == 201

    pid = _new_prescription(admin)
    item = _add_item(admin, pid)

    operator = TestClient(app)
    login = operator.post("/api/v1/auth/login", json={
        "username": "decider_op", "password": "OperatorPass1"})
    assert login.status_code == 200

    r = operator.post(
        f"/api/v1/prescriptions/{pid}/items/{item['id']}/decision",
        json={"decision": "approved", "reason": "تأیید اپراتور"})
    assert r.status_code == 200
    decision = {row["id"]: row for row in r.json()["items"]}[item["id"]]["decision"]
    assert decision["decided_by_username"] == "decider_op"
    assert decision["decided_by_name"] == "اپراتور تصمیم‌گیر"


def test_prescription_page_has_decision_controls(client):
    c, _ = client
    pid = _new_prescription(c)
    html = c.get(f"/prescriptions/{pid}").text
    assert 'id="items-result"' in html
    for token in (
        "تصمیم انسانی ثبت‌شده",
        "علت تصمیم (اختیاری)",
        "علت تصمیم جدید (اختیاری)",
        "تأیید",
        "رد",
        "/decision",
        "renderDecision",
        "decision_label",
        "تصمیم انسانی ثبت شد.",
    ):
        assert token in html
