"""تست‌های اعتبارسنجی کد ملی و فرم/API ثبت نسخه."""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from auth_utils import authenticate  # noqa: E402

from api.main import app  # noqa: E402
from api.validation import normalize_digits, validate_national_code  # noqa: E402

VALID = "0499370899"  # کد ملی معتبر آزمایشی


# --------------------------------------------------------------------------- #
# اعتبارسنجی
# --------------------------------------------------------------------------- #
def test_normalize_digits_persian_and_arabic():
    assert normalize_digits("۰۱۲۳۴۵۶۷۸۹") == "0123456789"
    assert normalize_digits("٠١٢٣٤٥٦٧٨٩") == "0123456789"
    assert normalize_digits("  ۱۲۳  ") == "123"


def test_valid_national_code():
    ok, code, msg = validate_national_code(VALID)
    assert ok and code == VALID and msg == ""


def test_valid_national_code_with_persian_digits():
    persian = VALID.translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))
    ok, code, _ = validate_national_code(persian)
    assert ok and code == VALID


@pytest.mark.parametrize("bad,part", [
    ("0499370890", "رقم کنترل"),
    ("12345", "۱۰ رقم"),
    ("abcdefghij", "۱۰ رقم"),
    ("1111111111", "نامعتبر"),
    ("", "۱۰ رقم"),
])
def test_invalid_national_codes(bad, part):
    ok, _, msg = validate_national_code(bad)
    assert not ok
    assert part in msg


# --------------------------------------------------------------------------- #
# API و صفحهٔ وب
# --------------------------------------------------------------------------- #
@pytest.fixture()
def client(tmp_path, monkeypatch):
    db = tmp_path / "intake.db"
    monkeypatch.setenv("TAMIN_DB", str(db))
    c = authenticate(TestClient(app), monkeypatch)
    return c, db


def test_form_page_is_persian_rtl(client):
    c, _ = client
    r = c.get("/prescriptions/new")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    html = r.text
    assert 'dir="rtl"' in html and 'lang="fa"' in html
    assert "کد ملی" in html and "کد رهگیری" in html
    assert "/api/v1/prescriptions" in html
    assert "۰۱۲۳۴۵۶۷۸۹" in html or "\u06F0" in html


def test_root_links_to_form(client):
    c, _ = client
    body = c.get("/").json()
    assert body["فرم ثبت نسخه"] == "/prescriptions/new"


def test_post_valid_prescription_saves_raw_pending(client):
    c, db = client
    r = c.post("/api/v1/prescriptions",
               json={"national_code": "۰۴۹۹۳۷۰۸۹۹", "tracking_code": "۱۲۳۴۵۶"})
    assert r.status_code == 201
    body = r.json()
    assert body["national_code"] == VALID
    assert body["tracking_code"] == "123456"
    assert body["status"] == "pending_retrieval"
    assert body["status_label"] == "در انتظار دریافت"
    assert "در انتظار دریافت" in body["message"]

    con = sqlite3.connect(db)
    rows = con.execute(
        "SELECT national_code, tracking_code, status FROM prescription").fetchall()
    con.close()
    assert rows == [(VALID, "123456", "pending_retrieval")]


def test_post_invalid_national_code_is_rejected_and_not_saved(client):
    c, db = client
    r = c.post("/api/v1/prescriptions",
               json={"national_code": "0499370890", "tracking_code": "123456"})
    assert r.status_code == 422
    assert "رقم کنترل" in r.json()["detail"]

    con = sqlite3.connect(db)
    count = con.execute("SELECT COUNT(*) FROM prescription").fetchone()[0]
    con.close()
    assert count == 0


def test_post_missing_tracking_code_is_rejected(client):
    c, db = client
    r = c.post("/api/v1/prescriptions",
               json={"national_code": VALID, "tracking_code": "  "})
    assert r.status_code == 422
    assert "کد رهگیری" in r.json()["detail"]

    con = sqlite3.connect(db)
    count = con.execute("SELECT COUNT(*) FROM prescription").fetchone()[0]
    con.close()
    assert count == 0
