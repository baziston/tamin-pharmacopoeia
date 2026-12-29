"""تست‌های ورود کاربران، کوکی نشست امن و محافظت از صفحه‌ها/APIها."""
from __future__ import annotations

import hashlib
import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from api.auth_service import (  # noqa: E402
    hash_password,
    session_ttl_seconds,
    verify_password,
)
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
    db = tmp_path / "auth.db"
    monkeypatch.setenv("TAMIN_DB", str(db))
    monkeypatch.delenv("TAMIN_ADMIN_USERNAME", raising=False)
    monkeypatch.delenv("TAMIN_ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("TAMIN_SESSION_TTL_HOURS", raising=False)
    return db


def _login(c: TestClient, username=TEST_ADMIN_USERNAME,
           password=TEST_ADMIN_PASSWORD):
    return c.post("/api/v1/auth/login", json={
        "username": username, "password": password,
    })


def test_login_page_is_persian_rtl_and_public(env_db):
    c = TestClient(app)
    r = c.get("/login")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    html = r.text
    assert 'dir="rtl"' in html and 'lang="fa"' in html
    assert "ورود به سامانه" in html
    assert "نام کاربری" in html and "رمز عبور" in html
    assert 'id="login-error"' in html
    assert "/api/v1/auth/login" in html
    assert "/auth-bar.js" not in html


def test_protected_pages_redirect_and_protected_apis_return_401(env_db):
    c = TestClient(app)

    for path in ("/prescriptions/new", "/prescriptions/1", "/prescriptions/1/print",
                 "/contracts"):
        r = c.get(path, follow_redirects=False)
        assert r.status_code == 303, path
        assert r.headers["location"] == "/login"

    api_calls = [
        ("POST", "/api/v1/prescriptions",
         {"national_code": VALID_NATIONAL_CODE, "tracking_code": "TRK-1"}),
        ("POST", "/api/v1/prescriptions/1/retrieve", None),
        ("GET", "/api/v1/prescriptions/1/evaluation", None),
        ("GET", "/api/v1/supplementary-contracts", None),
        ("POST", "/api/v1/supplementary-contracts",
         {"name": "x", "insurer": "y", "coverage_cap_rial": 1000,
          "franchise_percent": "0", "excluded_drug_codes": []}),
    ]
    for method, path, body in api_calls:
        if method == "GET":
            r = c.get(path)
        else:
            r = c.post(path, json=body)
        assert r.status_code == 401, (method, path)
        assert "وارد شوید" in r.json()["detail"]

    # مسیرهای عمومی همچنان باز هستند
    assert c.get("/").status_code == 200
    assert c.get("/api/v1/drugs?q=x").status_code == 200


def test_initial_admin_from_env_login_cookie_and_session_storage(env_db, monkeypatch):
    monkeypatch.setenv("TAMIN_ADMIN_USERNAME", TEST_ADMIN_USERNAME)
    monkeypatch.setenv("TAMIN_ADMIN_PASSWORD", TEST_ADMIN_PASSWORD)
    monkeypatch.setenv("TAMIN_ADMIN_FULL_NAME", TEST_ADMIN_FULL_NAME)
    c = TestClient(app)
    r = _login(c)

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["user"]["username"] == TEST_ADMIN_USERNAME
    assert body["user"]["full_name"] == TEST_ADMIN_FULL_NAME
    assert body["user"]["role"] == "pharmacist"
    assert body["user"]["role_label"] == "مسئول فنی"
    assert body["message"] == "ورود موفقیت‌آمیز بود."

    set_cookie = r.headers.get("set-cookie", "").lower()
    assert "tamin_session=" in set_cookie
    assert "httponly" in set_cookie
    assert "samesite=lax" in set_cookie
    assert "max-age=43200" in set_cookie
    assert "path=/" in set_cookie

    token = c.cookies.get("tamin_session")
    assert token and len(token) >= 32

    con = sqlite3.connect(env_db)
    user = con.execute(
        "SELECT username, full_name, role, is_active, password_hash FROM app_user"
    ).fetchone()
    assert user[0] == TEST_ADMIN_USERNAME
    assert user[1] == TEST_ADMIN_FULL_NAME
    assert user[2] == "pharmacist"
    assert bool(user[3]) is True
    assert user[4].startswith("pbkdf2_sha256$")
    assert TEST_ADMIN_PASSWORD not in user[4]

    stored = con.execute("SELECT token_hash, revoked_at FROM user_session").fetchone()
    assert stored[0] == hashlib.sha256(token.encode("utf-8")).hexdigest()
    assert stored[0] != token
    assert stored[1] is None
    con.close()

    me = c.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["role_label"] == "مسئول فنی"

    # پس از ورود، APIها و صفحه‌های محافظت‌شده در دسترس‌اند
    created = c.post("/api/v1/prescriptions", json={
        "national_code": VALID_NATIONAL_CODE, "tracking_code": "TRK-AUTH",
    })
    assert created.status_code == 201
    assert c.get("/prescriptions/new").status_code == 200
    assert c.get("/contracts").status_code == 200

    # ورود دوباره کاربر تکراری نمی‌سازد
    assert _login(c).status_code == 200
    con = sqlite3.connect(env_db)
    assert con.execute("SELECT COUNT(*) FROM app_user").fetchone()[0] == 1
    con.close()


def test_login_errors_for_wrong_or_inactive_user(env_db, monkeypatch):
    monkeypatch.setenv("TAMIN_ADMIN_USERNAME", TEST_ADMIN_USERNAME)
    monkeypatch.setenv("TAMIN_ADMIN_PASSWORD", TEST_ADMIN_PASSWORD)
    c = TestClient(app)
    # ساخت مدیر با ورود موفق
    assert _login(c).status_code == 200

    fresh = TestClient(app)
    wrong = _login(fresh, password="wrong-password")
    assert wrong.status_code == 401
    assert "نام کاربری یا رمز عبور نادرست است." in wrong.json()["detail"]
    assert fresh.cookies.get("tamin_session") is None

    unknown = _login(fresh, username="nobody")
    assert unknown.status_code == 401

    empty = fresh.post("/api/v1/auth/login", json={"username": "", "password": ""})
    assert empty.status_code == 401

    con = sqlite3.connect(env_db)
    con.execute("UPDATE app_user SET is_active = 0")
    con.commit()
    con.close()
    inactive = _login(TestClient(app))
    assert inactive.status_code == 401


def test_session_expiry_and_ttl_cookie(env_db, monkeypatch):
    monkeypatch.setenv("TAMIN_SESSION_TTL_HOURS", "1")
    assert session_ttl_seconds() == 3600

    c = TestClient(app)
    authenticate(c, monkeypatch)
    login_again = _login(c)
    assert login_again.status_code == 200
    assert "max-age=3600" in login_again.headers.get("set-cookie", "").lower()
    token = c.cookies.get("tamin_session")
    assert c.get("/api/v1/auth/me").status_code == 200

    con = sqlite3.connect(env_db)
    con.execute("UPDATE user_session SET expires_at = ?",
                ("2000-01-01T00:00:00+00:00",))
    con.commit()
    con.close()

    expired_client = TestClient(app)
    expired_client.cookies.set("tamin_session", token)
    assert expired_client.get("/api/v1/auth/me").status_code == 401
    assert expired_client.get("/api/v1/supplementary-contracts").status_code == 401


def test_logout_revokes_session_and_clears_cookie(env_db, monkeypatch):
    c = TestClient(app)
    authenticate(c, monkeypatch)
    old_token = c.cookies.get("tamin_session")
    assert c.get("/api/v1/auth/me").status_code == 200

    logout = c.post("/api/v1/auth/logout")
    assert logout.status_code == 200
    assert logout.json()["message"] == "از حساب خارج شدید."
    assert "tamin_session=" in logout.headers.get("set-cookie", "")
    assert c.get("/api/v1/auth/me").status_code == 401
    assert c.get("/api/v1/supplementary-contracts").status_code == 401

    # توکن قدیمی حتی در صورت ارسال دستی هم دیگر معتبر نیست
    replay = TestClient(app)
    replay.cookies.set("tamin_session", old_token)
    assert replay.get("/api/v1/auth/me").status_code == 401

    con = sqlite3.connect(env_db)
    revoked = con.execute("SELECT revoked_at FROM user_session").fetchone()[0]
    con.close()
    assert revoked is not None


def test_password_hash_helpers():
    first = hash_password("secret-pass")
    second = hash_password("secret-pass")
    assert first.startswith("pbkdf2_sha256$")
    assert first != second
    assert verify_password("secret-pass", first) is True
    assert verify_password("wrong", first) is False
    assert verify_password("secret-pass", "bad-format") is False
    assert verify_password("secret-pass", None) is False


def test_auth_bar_script_and_internal_pages_include_it(env_db, monkeypatch):
    c = TestClient(app)
    script = c.get("/auth-bar.js")
    assert script.status_code == 200
    assert "javascript" in script.headers["content-type"]
    js = script.text
    for token in ("/api/v1/auth/me", "نقش:", "خروج", "/api/v1/auth/logout",
                  "tamin-topbar", "کاربر:"):
        assert token in js

    authenticate(c, monkeypatch)
    created = c.post("/api/v1/prescriptions", json={
        "national_code": VALID_NATIONAL_CODE, "tracking_code": "TRK-BAR",
    })
    assert created.status_code == 201
    pid = created.json()["id"]
    for path in ("/prescriptions/new", f"/prescriptions/{pid}",
                 f"/prescriptions/{pid}/print", "/contracts"):
        r = c.get(path)
        assert r.status_code == 200, path
        assert '<script src="/auth-bar.js"></script>' in r.text


def test_ttl_seconds_rejects_invalid_env():
    assert session_ttl_seconds({"TAMIN_SESSION_TTL_HOURS": "bad"}) == 12 * 3600
    assert session_ttl_seconds({"TAMIN_SESSION_TTL_HOURS": "-1"}) == 12 * 3600
    assert session_ttl_seconds({"TAMIN_SESSION_TTL_HOURS": "0.5"}) == 1800
