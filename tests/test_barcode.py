"""تست‌های ثبت و نمایش بارکد اصالت اقلام نسخه."""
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
from auth_utils import authenticate  # noqa: E402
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
    db = tmp_path / "barcode.db"
    _make_db(db)
    monkeypatch.setenv("TAMIN_DB", str(db))
    return authenticate(TestClient(app), monkeypatch), db


def _new_prescription(c: TestClient, tracking: str = "TRK-BARCODE-1") -> int:
    response = c.post("/api/v1/prescriptions", json={
        "national_code": VALID_NATIONAL_CODE, "tracking_code": tracking,
    })
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _add_item(c: TestClient, pid: int) -> int:
    response = c.post(f"/api/v1/prescriptions/{pid}/items", json={
        "drug_code": "01279", "quantity": "1", "is_electronic": True,
    })
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _put_barcode(c: TestClient, pid: int, item_id: int, barcode):
    return c.put(f"/api/v1/prescriptions/{pid}/items/{item_id}/barcode",
                 json={"barcode": barcode})


def _barcode_of(payload: dict, item_id: int):
    row = next(item for item in payload["items"] if item["id"] == item_id)
    return row["barcode"]


def test_barcode_saved_updated_and_returned_in_evaluation(client):
    c, db = client
    pid = _new_prescription(c)
    item_id = _add_item(c, pid)

    initial = c.get(f"/api/v1/prescriptions/{pid}/evaluation")
    assert initial.status_code == 200
    assert _barcode_of(initial.json(), item_id) is None

    saved = _put_barcode(c, pid, item_id, "6261234567890")
    assert saved.status_code == 200, saved.text
    assert _barcode_of(saved.json(), item_id) == "6261234567890"

    evaluation = c.get(f"/api/v1/prescriptions/{pid}/evaluation")
    assert evaluation.status_code == 200
    assert _barcode_of(evaluation.json(), item_id) == "6261234567890"

    # ویرایش مجاز است و ارقام فارسی هم به لاتین تبدیل می‌شوند
    updated = _put_barcode(c, pid, item_id, " ۱۲۳۴۵۶۷۸ ")
    assert updated.status_code == 200, updated.text
    assert _barcode_of(updated.json(), item_id) == "12345678"

    con = sqlite3.connect(db)
    stored = con.execute(
        "SELECT barcode FROM prescription_item WHERE id=?", (item_id,)
    ).fetchone()[0]
    con.close()
    assert stored == "12345678"


def test_barcode_accepts_allowed_characters_and_max_length(client):
    c, _ = client
    pid = _new_prescription(c)
    item_id = _add_item(c, pid)

    mixed = _put_barcode(c, pid, item_id, "AB-12_x")
    assert mixed.status_code == 200, mixed.text
    assert _barcode_of(mixed.json(), item_id) == "AB-12_x"

    longest = "1" * 64
    ok = _put_barcode(c, pid, item_id, longest)
    assert ok.status_code == 200, ok.text
    assert _barcode_of(ok.json(), item_id) == longest


@pytest.mark.parametrize("bad,part", [
    ("", "وارد کنید"),
    ("   ", "وارد کنید"),
    (None, "وارد کنید"),
    ("1" * 65, "۶۴"),
    ("123 456", "بارکد"),
    ("123@45", "بارکد"),
    ("123$", "بارکد"),
    ("۱۲۳آ", "بارکد"),
])
def test_barcode_validation_errors_are_persian_422(client, bad, part):
    c, _ = client
    pid = _new_prescription(c)
    item_id = _add_item(c, pid)

    response = _put_barcode(c, pid, item_id, bad)
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert part in detail
    assert "بارکد" in detail


def test_invalid_barcode_does_not_overwrite_saved_value(client):
    c, _ = client
    pid = _new_prescription(c)
    item_id = _add_item(c, pid)
    assert _put_barcode(c, pid, item_id, "111").status_code == 200

    failed = _put_barcode(c, pid, item_id, "bad value!")
    assert failed.status_code == 422
    evaluation = c.get(f"/api/v1/prescriptions/{pid}/evaluation").json()
    assert _barcode_of(evaluation, item_id) == "111"


def test_barcode_endpoint_ownership_and_login(client):
    c, _ = client
    pid = _new_prescription(c)
    item_id = _add_item(c, pid)

    missing_prescription = _put_barcode(c, 999, item_id, "12345")
    assert missing_prescription.status_code == 404

    missing_item = _put_barcode(c, pid, 999, "12345")
    assert missing_item.status_code == 404

    other_pid = _new_prescription(c, tracking="TRK-BARCODE-2")
    wrong_owner = _put_barcode(c, other_pid, item_id, "12345")
    assert wrong_owner.status_code == 404

    anon = TestClient(app)
    anonymous = anon.put(
        f"/api/v1/prescriptions/{pid}/items/{item_id}/barcode",
        json={"barcode": "12345"},
    )
    assert anonymous.status_code == 401


def test_prescription_page_has_barcode_controls_and_print_column(client):
    c, _ = client
    pid = _new_prescription(c)
    item_id = _add_item(c, pid)
    assert _put_barcode(c, pid, item_id, "987654321").status_code == 200

    detail_page = c.get(f"/prescriptions/{pid}")
    assert detail_page.status_code == 200
    html = detail_page.text
    for token in ("بارکد اصالت", "ذخیرهٔ بارکد", "/barcode",
                  "بارکد اصالت ذخیره شد."):
        assert token in html
    assert 'input.maxLength = 64' in html

    print_page = c.get(f"/prescriptions/{pid}/print")
    assert print_page.status_code == 200
    print_html = print_page.text
    assert "بارکد اصالت" in print_html
    assert "item.barcode" in print_html
    assert 'colspan="7"' in print_html
