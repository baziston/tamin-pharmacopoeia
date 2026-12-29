"""تست‌های ثبت رویدادهای امنیتی و ممیزی و صفحه/API ممیزی."""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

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
from tamin_adapter.client import RetrievalOutcome  # noqa: E402

VALID_NATIONAL_CODE = "0499370899"


@pytest.fixture()
def env_db(tmp_path, monkeypatch):
    db = tmp_path / "audit.db"
    monkeypatch.setenv("TAMIN_DB", str(db))
    for key in ("TAMIN_ADMIN_USERNAME", "TAMIN_ADMIN_PASSWORD",
                "TAMIN_ADMIN_FULL_NAME"):
        monkeypatch.delenv(key, raising=False)
    return db


def _admin(monkeypatch):
    return authenticate(TestClient(app), monkeypatch)


def _all_events(db):
    con = sqlite3.connect(db)
    rows = con.execute(
        "SELECT event_type, username, user_full_name, user_role, description,"
        " created_at FROM audit_event ORDER BY id"
    ).fetchall()
    con.close()
    return rows


def test_audit_page_requires_login_and_pharmacist(env_db, monkeypatch):
    anon = TestClient(app)
    r = anon.get("/audit", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login"
    assert anon.get("/api/v1/audit").status_code == 401

    admin = _admin(monkeypatch)
    r = admin.get("/audit")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    html = r.text
    assert 'dir="rtl"' in html and 'lang="fa"' in html
    assert "رویدادهای امنیتی و ممیزی" in html
    for label in ("از تاریخ", "تا تاریخ", "کاربر", "نوع رویداد", "نمایش",
                  "زمان", "نقش", "توضیح کوتاه", "رویدادی ثبت نشده است",
                  "ورود موفق", "ورود ناموفق", "خروج", "ساخت کاربر",
                  "ویرایش کاربر", "ساخت قرارداد", "ویرایش قرارداد",
                  "دریافت نسخه", "خطای نشست"):
        assert label in html
    assert "/api/v1/audit" in html
    assert '<script src="/auth-bar.js"></script>' in html

    created = admin.post("/api/v1/users", json={
        "full_name": "اپراتور ممیزی", "username": "audit_op",
        "role": "operator", "password": "OperatorPass1", "is_active": True,
    })
    assert created.status_code == 201
    operator = TestClient(app)
    login = operator.post("/api/v1/auth/login", json={
        "username": "audit_op", "password": "OperatorPass1"})
    assert login.status_code == 200
    page = operator.get("/audit")
    assert page.status_code == 403
    assert "دسترسی غیرمجاز" in page.text
    api = operator.get("/api/v1/audit")
    assert api.status_code == 403
    assert "مسئول فنی" in api.json()["detail"]


def test_login_failure_success_and_logout_events_without_secrets(
        env_db, monkeypatch):
    monkeypatch.setenv("TAMIN_ADMIN_USERNAME", TEST_ADMIN_USERNAME)
    monkeypatch.setenv("TAMIN_ADMIN_PASSWORD", TEST_ADMIN_PASSWORD)
    monkeypatch.setenv("TAMIN_ADMIN_FULL_NAME", TEST_ADMIN_FULL_NAME)

    c = TestClient(app)
    bad = c.post("/api/v1/auth/login", json={
        "username": TEST_ADMIN_USERNAME, "password": "WrongPass!999"})
    assert bad.status_code == 401
    ok = c.post("/api/v1/auth/login", json={
        "username": TEST_ADMIN_USERNAME, "password": TEST_ADMIN_PASSWORD})
    assert ok.status_code == 200
    token = c.cookies.get("tamin_session")
    out = c.post("/api/v1/auth/logout")
    assert out.status_code == 200

    rows = _all_events(env_db)
    types = [row[0] for row in rows]
    assert types == ["login_failed", "login_success", "logout"]

    failed = rows[0]
    assert failed[1] == TEST_ADMIN_USERNAME
    assert failed[3] is None
    assert "تلاش ناموفق" in failed[4]
    for row in rows:
        joined = " ".join(str(part or "") for part in row)
        assert "WrongPass!999" not in joined
        assert TEST_ADMIN_PASSWORD not in joined
        assert token not in joined
    assert failed[2] is None
    assert rows[1][3] == "pharmacist"
    assert rows[2][3] == "pharmacist"
    assert rows[2][1] == TEST_ADMIN_USERNAME


def test_user_and_contract_events_logged_without_passwords(env_db, monkeypatch):
    admin = _admin(monkeypatch)
    created = admin.post("/api/v1/users", json={
        "full_name": "کاربر هدف", "username": "target_user",
        "role": "operator", "password": "TargetSecret1", "is_active": True,
    })
    assert created.status_code == 201
    uid = created.json()["id"]
    updated = admin.put(f"/api/v1/users/{uid}", json={
        "full_name": "کاربر ویرایش‌شده", "role": "pharmacist",
        "is_active": True, "password": "NewTargetSecret2",
    })
    assert updated.status_code == 200

    contract = admin.post("/api/v1/supplementary-contracts", json={
        "name": "قرارداد ممیزی", "insurer": "Rasa TPA",
        "coverage_cap_rial": 500000, "franchise_percent": "20",
        "excluded_drug_codes": [],
    })
    assert contract.status_code == 201
    cid = contract.json()["id"]
    updated_contract = admin.put(f"/api/v1/supplementary-contracts/{cid}", json={
        "name": "قرارداد ممیزی ویرایش", "insurer": "بیمهٔ دی",
        "coverage_cap_rial": 600000, "franchise_percent": "25",
        "excluded_drug_codes": ["01279"],
    })
    assert updated_contract.status_code == 200

    rows = _all_events(env_db)
    by_type = {}
    for row in rows:
        by_type.setdefault(row[0], []).append(row)

    assert "user_created" in by_type
    created_ev = by_type["user_created"][-1]
    assert created_ev[1] == TEST_ADMIN_USERNAME
    assert created_ev[3] == "pharmacist"
    assert "target_user" in created_ev[4]
    assert "اپراتور" in created_ev[4]

    updated_ev = by_type["user_updated"][-1]
    assert updated_ev[1] == TEST_ADMIN_USERNAME
    assert "target_user" in updated_ev[4]
    assert "رمز عبور" in updated_ev[4]

    contract_ev = by_type["contract_created"][-1]
    assert "قرارداد ممیزی" in contract_ev[4]
    contract_upd_ev = by_type["contract_updated"][-1]
    assert "قرارداد ممیزی ویرایش" in contract_upd_ev[4]

    everything = " ".join(
        str(part or "") for row in rows for part in row
    )
    for secret in ("TargetSecret1", "NewTargetSecret2", TEST_ADMIN_PASSWORD):
        assert secret not in everything


def test_prescription_retrieval_event_has_no_patient_identity(
        env_db, monkeypatch):
    admin = _admin(monkeypatch)
    tracking = "TRK-PRIVATE-9988"
    rx = admin.post("/api/v1/prescriptions", json={
        "national_code": VALID_NATIONAL_CODE, "tracking_code": tracking,
    })
    assert rx.status_code == 201
    pid = rx.json()["id"]
    monkeypatch.setattr(
        "api.main.fetch_tamin_prescription",
        lambda national_code, tracking_code: RetrievalOutcome(
            status="awaiting_manual",
            message="ورود دستی لازم است",
            raw_response="{}",
            http_status=200,
        ),
    )
    res = admin.post(f"/api/v1/prescriptions/{pid}/retrieve")
    assert res.status_code == 200

    rows = _all_events(env_db)
    event = next(row for row in rows if row[0] == "prescription_retrieved")
    assert event[1] == TEST_ADMIN_USERNAME
    assert str(pid) in event[4]
    assert "منتظر ورود دستی" in event[4]
    assert VALID_NATIONAL_CODE not in event[4]
    assert tracking not in event[4]
    assert VALID_NATIONAL_CODE not in " ".join(str(p or "") for p in event)
    assert tracking not in " ".join(str(p or "") for p in event)


def test_session_error_events_for_expired_and_forbidden_access(
        env_db, monkeypatch):
    admin = _admin(monkeypatch)
    token = admin.cookies.get("tamin_session")
    con = sqlite3.connect(env_db)
    con.execute("UPDATE user_session SET expires_at = ?",
                ("2000-01-01T00:00:00+00:00",))
    con.commit()
    con.close()

    expired = TestClient(app)
    expired.cookies.set("tamin_session", token)
    r = expired.get("/api/v1/reports/prescriptions")
    assert r.status_code == 401

    rows = _all_events(env_db)
    session_rows = [row for row in rows if row[0] == "session_error"]
    assert session_rows
    last = session_rows[-1]
    assert last[1] == TEST_ADMIN_USERNAME
    assert last[3] == "pharmacist"
    assert "/api/v1/reports/prescriptions" in last[4]
    assert token not in " ".join(str(p or "") for p in last)

    # تلاش اپراتور برای پنل مخصوص مسئول فنی هم به‌عنوان خطای نشست/دسترسی ثبت می‌شود
    operator = TestClient(app)
    monkeypatch.setenv("TAMIN_ADMIN_USERNAME", TEST_ADMIN_USERNAME)
    monkeypatch.setenv("TAMIN_ADMIN_PASSWORD", TEST_ADMIN_PASSWORD)
    monkeypatch.setenv("TAMIN_ADMIN_FULL_NAME", TEST_ADMIN_FULL_NAME)
    admin2 = _admin(monkeypatch)
    created = admin2.post("/api/v1/users", json={
        "full_name": "اپراتور دسترسی", "username": "session_op",
        "role": "operator", "password": "OperatorPass1", "is_active": True,
    })
    assert created.status_code == 201
    login = operator.post("/api/v1/auth/login", json={
        "username": "session_op", "password": "OperatorPass1"})
    assert login.status_code == 200
    denied = operator.get("/api/v1/audit")
    assert denied.status_code == 403
    rows = _all_events(env_db)
    denied_rows = [row for row in rows if row[0] == "session_error"
                   and "دسترسی غیرمجاز" in (row[4] or "")]
    assert denied_rows
    assert denied_rows[-1][1] == "session_op"
    assert denied_rows[-1][3] == "operator"


def test_audit_api_filters_validation_and_order(env_db, monkeypatch):
    admin = _admin(monkeypatch)
    # چند رویداد با کاربران متفاوت بساز
    admin.post("/api/v1/users", json={
        "full_name": "کاربر الف", "username": "filter_user",
        "role": "operator", "password": "OperatorPass1", "is_active": True,
    })
    other = TestClient(app)
    assert other.post("/api/v1/auth/login", json={
        "username": "filter_user", "password": "OperatorPass1"}).status_code == 200
    assert other.post("/api/v1/auth/logout").status_code == 200

    # تاریخ رویدادها را برای آزمون بازه ثابت می‌کنیم
    con = sqlite3.connect(env_db)
    ids = [row[0] for row in con.execute(
        "SELECT id FROM audit_event ORDER BY id").fetchall()]
    assert len(ids) >= 2
    for index, event_id in enumerate(ids):
        day = 10 + (index % 2)
        con.execute(
            "UPDATE audit_event SET created_at=? WHERE id=?",
            (f"2026-02-{day:02d}T10:00:00+00:00", event_id),
        )
    con.commit()
    con.close()

    response = admin.get("/api/v1/audit")
    assert response.status_code == 200
    body = response.json()
    events = body["events"]
    assert events
    assert "national_code" not in events[0]
    for event in events:
        for key in ("id", "created_at", "username", "full_name", "role",
                    "role_label", "event_type", "event_label", "description"):
            assert key in event
    # مرتب‌سازی نزولی بر اساس زمان
    timestamps = [event["created_at"] for event in events]
    assert timestamps == sorted(timestamps, reverse=True)

    filtered = admin.get("/api/v1/audit",
                         params={"username": "filter_user",
                                 "event_type": "logout"})
    assert filtered.status_code == 200
    assert len(filtered.json()["events"]) == 1
    event = filtered.json()["events"][0]
    assert event["username"] == "filter_user"
    assert event["event_type"] == "logout"
    assert event["event_label"] == "خروج"
    assert event["role_label"] == "اپراتور"

    failed_login = admin.get("/api/v1/audit",
                             params={"event_type": "login_failed"})
    # هیچ ورود ناموفقی در این تست رخ نداده؛ فیلتر باید خالی برگردد
    assert failed_login.status_code == 200
    assert failed_login.json()["events"] == []

    dated = admin.get("/api/v1/audit",
                      params={"from": "2026-02-11", "to": "2026-02-11"})
    assert dated.status_code == 200
    assert dated.json()["events"]
    assert all(e["created_at"].startswith("2026-02-11")
               for e in dated.json()["events"])

    assert admin.get("/api/v1/audit",
                     params={"from": "bad-date"}).status_code == 422
    assert admin.get("/api/v1/audit",
                     params={"to": "bad"}).status_code == 422
    inverted = admin.get("/api/v1/audit",
                         params={"from": "2026-02-20", "to": "2026-02-10"})
    assert inverted.status_code == 422
    assert "بعد از" in inverted.json()["detail"]
    bad_type = admin.get("/api/v1/audit", params={"event_type": "unknown"})
    assert bad_type.status_code == 422
    assert "نوع رویداد" in bad_type.json()["detail"]
