"""تست‌های پنل مدیریت کاربران و نقش‌ها."""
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

VALID_NATIONAL_CODE = "0499370899"


@pytest.fixture()
def env_db(tmp_path, monkeypatch):
    db = tmp_path / "users.db"
    monkeypatch.setenv("TAMIN_DB", str(db))
    for key in ("TAMIN_ADMIN_USERNAME", "TAMIN_ADMIN_PASSWORD",
                "TAMIN_ADMIN_FULL_NAME"):
        monkeypatch.delenv(key, raising=False)
    return db


def _admin(monkeypatch):
    return authenticate(TestClient(app), monkeypatch)


def _create_operator(admin, username="operator1",
                     password="OperatorPass1"):
    r = admin.post("/api/v1/users", json={
        "full_name": "اپراتور آزمایشی",
        "username": username,
        "role": "operator",
        "password": password,
        "is_active": True,
    })
    assert r.status_code == 201, r.text
    return r.json()


def _login(username, password, monkeypatch):
    monkeypatch.setenv("TAMIN_ADMIN_USERNAME", TEST_ADMIN_USERNAME)
    monkeypatch.setenv("TAMIN_ADMIN_PASSWORD", TEST_ADMIN_PASSWORD)
    monkeypatch.setenv("TAMIN_ADMIN_FULL_NAME", TEST_ADMIN_FULL_NAME)
    c = TestClient(app)
    r = c.post("/api/v1/auth/login", json={
        "username": username, "password": password,
    })
    return c, r


def test_users_page_requires_login_and_has_panel_layout(env_db, monkeypatch):
    anon = TestClient(app)
    r = anon.get("/users", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login"

    admin = _admin(monkeypatch)
    r = admin.get("/users")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    html = r.text
    assert 'dir="rtl"' in html and 'lang="fa"' in html
    assert "مدیریت کاربران و نقش‌ها" in html
    for label in ("نام کامل", "نام کاربری", "نقش", "وضعیت فعال",
                  "آخرین ورود", "عملیات", "ویرایش", "رمز عبور",
                  "حساب فعال است"):
        assert label in html
    assert 'id="full_name"' in html and 'id="username"' in html
    assert 'id="role"' in html and 'id="password"' in html
    assert 'id="is_active"' in html
    assert '<option value="pharmacist">مسئول فنی</option>' in html
    assert '<option value="operator">اپراتور</option>' in html
    assert "/api/v1/users" in html
    assert '<script src="/auth-bar.js"></script>' in html


def test_admin_lists_creates_and_updates_users(env_db, monkeypatch):
    admin = _admin(monkeypatch)

    listed = admin.get("/api/v1/users")
    assert listed.status_code == 200
    rows = listed.json()
    assert len(rows) == 1
    assert rows[0]["username"] == TEST_ADMIN_USERNAME
    assert rows[0]["full_name"] == TEST_ADMIN_FULL_NAME
    assert rows[0]["role"] == "pharmacist"
    assert rows[0]["role_label"] == "مسئول فنی"
    assert rows[0]["is_active"] is True
    assert rows[0]["last_login_at"] is not None

    created = _create_operator(admin)
    assert created["username"] == "operator1"
    assert created["full_name"] == "اپراتور آزمایشی"
    assert created["role"] == "operator"
    assert created["role_label"] == "اپراتور"
    assert created["is_active"] is True
    assert created["last_login_at"] is None
    assert created["created_at"]
    assert "password" not in created

    con = sqlite3.connect(env_db)
    row = con.execute(
        "SELECT password_hash, role, is_active FROM app_user WHERE username=?",
        ("operator1",)).fetchone()
    con.close()
    assert row[0].startswith("pbkdf2_sha256$")
    assert "OperatorPass1" not in row[0]
    assert row[1] == "operator"
    assert bool(row[2]) is True

    duplicates = admin.post("/api/v1/users", json={
        "full_name": "تکراری", "username": "operator1",
        "role": "operator", "password": "AnotherPass1",
    })
    assert duplicates.status_code == 409
    assert "نام کاربری" in duplicates.json()["detail"]

    for bad in (
        {"full_name": "", "username": "u123", "role": "operator",
         "password": "StrongPass1"},
        {"full_name": "x", "username": "ab", "role": "operator",
         "password": "StrongPass1"},
        {"full_name": "x", "username": "a b", "role": "operator",
         "password": "StrongPass1"},
        {"full_name": "x", "username": "u124", "role": "admin",
         "password": "StrongPass1"},
        {"full_name": "x", "username": "u125", "role": "operator",
         "password": "short"},
    ):
        r = admin.post("/api/v1/users", json=bad)
        assert r.status_code == 422, bad

    updated = admin.put(f"/api/v1/users/{created['id']}", json={
        "full_name": "کاربر ویرایش‌شده",
        "role": "pharmacist",
        "is_active": True,
        "password": "NewPassword2",
    })
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert body["full_name"] == "کاربر ویرایش‌شده"
    assert body["role"] == "pharmacist"
    assert body["role_label"] == "مسئول فنی"

    # رمز قبلی دیگر کار نمی‌کند و رمز جدید کار می‌کند
    _, old_login = _login("operator1", "OperatorPass1", monkeypatch)
    assert old_login.status_code == 401
    _, new_login = _login("operator1", "NewPassword2", monkeypatch)
    assert new_login.status_code == 200

    # ویرایش بدون رمز، رمز فعلی را تغییر نمی‌دهد
    keep = admin.put(f"/api/v1/users/{created['id']}", json={
        "full_name": "فقط نام تغییر کرد",
        "role": "operator",
        "is_active": True,
    })
    assert keep.status_code == 200
    _, still_new = _login("operator1", "NewPassword2", monkeypatch)
    assert still_new.status_code == 200

    assert admin.put("/api/v1/users/999", json={
        "full_name": "x", "role": "operator", "is_active": True,
    }).status_code == 404
    assert admin.put(f"/api/v1/users/{created['id']}", json={
        "full_name": "x", "role": "operator", "is_active": True,
        "password": "short",
    }).status_code == 422


def test_inactive_user_cannot_login_and_existing_session_becomes_invalid(
        env_db, monkeypatch):
    admin = _admin(monkeypatch)
    created = _create_operator(admin, username="op-inactive",
                               password="InactivePass1")

    operator, login = _login("op-inactive", "InactivePass1", monkeypatch)
    assert login.status_code == 200
    assert operator.get("/api/v1/auth/me").status_code == 200

    deactivated = admin.put(f"/api/v1/users/{created['id']}", json={
        "full_name": created["full_name"],
        "role": "operator",
        "is_active": False,
    })
    assert deactivated.status_code == 200
    assert deactivated.json()["is_active"] is False

    assert operator.get("/api/v1/auth/me").status_code == 401
    assert operator.get("/prescriptions/new", follow_redirects=False).status_code == 303

    _, blocked = _login("op-inactive", "InactivePass1", monkeypatch)
    assert blocked.status_code == 401

    reactivated = admin.put(f"/api/v1/users/{created['id']}", json={
        "full_name": created["full_name"],
        "role": "operator",
        "is_active": True,
    })
    assert reactivated.status_code == 200
    _, allowed = _login("op-inactive", "InactivePass1", monkeypatch)
    assert allowed.status_code == 200


def test_operator_cannot_access_user_panel_or_user_apis(env_db, monkeypatch):
    admin = _admin(monkeypatch)
    created = _create_operator(admin, username="op-limited",
                               password="LimitedPass1")

    operator, login = _login("op-limited", "LimitedPass1", monkeypatch)
    assert login.status_code == 200

    r = operator.get("/api/v1/users")
    assert r.status_code == 403
    assert "مسئول فنی" in r.json()["detail"]

    r = operator.post("/api/v1/users", json={
        "full_name": "x", "username": "newuser", "role": "operator",
        "password": "StrongPass1",
    })
    assert r.status_code == 403

    r = operator.put(f"/api/v1/users/{created['id']}", json={
        "full_name": "x", "role": "pharmacist", "is_active": True,
    })
    assert r.status_code == 403

    page = operator.get("/users")
    assert page.status_code == 403
    assert "دسترسی غیرمجاز" in page.text
    assert "مسئول فنی" in page.text

    # اپراتور به صفحه‌ها و APIهای عملیاتی خودش دسترسی دارد
    assert operator.get("/prescriptions/new").status_code == 200
    assert operator.get("/contracts").status_code == 200
    created_rx = operator.post("/api/v1/prescriptions", json={
        "national_code": VALID_NATIONAL_CODE,
        "tracking_code": "TRK-OP",
    })
    assert created_rx.status_code == 201
