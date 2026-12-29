"""تست‌های جست‌وجوی دارو در صفحهٔ نسخه (استفاده از /api/v1/drugs)."""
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
    db = tmp_path / "search.db"
    engine = create_engine(f"sqlite:///{db}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Drug(
            code="01279", name="VERAPAMIL HYDROCHLORIDE 40 mg TABLET",
            name_norm="verapamil hydrochloride 40 mg tablet",
            insured="است", prescribe_cap_num=300.0,
            price_without_subsidy=19437, org_share_percent=70.0,
            org_accepted_total=21000,
        ))
        session.commit()
    engine.dispose()
    monkeypatch.setenv("TAMIN_DB", str(db))
    return authenticate(TestClient(app), monkeypatch)


def _new_prescription(c: TestClient) -> int:
    r = c.post("/api/v1/prescriptions", json={
        "national_code": VALID_NATIONAL_CODE,
        "tracking_code": "TRK-SEARCH",
    })
    assert r.status_code == 201
    return r.json()["id"]


def test_prescription_page_has_drug_search_ui(client):
    pid = _new_prescription(client)
    html = client.get(f"/prescriptions/{pid}").text
    assert "جست‌وجوی دارو با نام یا کد" in html
    assert 'id="drug_search"' in html
    assert 'id="search-results"' in html
    assert 'id="selected-drug"' in html
    # ورود دستی کد دارو همچنان باقی است
    assert 'id="drug_code"' in html
    # جست‌وجو از API داروها با نام یا کد
    assert "/api/v1/drugs?limit=8&q=" in html
    assert "دارویی با این نام یا کد پیدا نشد." in html
    assert "وضعیت بیمه" in html
    assert "قیمت بدون یارانه" in html


def test_drug_search_api_supports_name_and_code_for_the_form(client):
    by_name = client.get("/api/v1/drugs", params={"q": "verapamil", "limit": 8})
    assert by_name.status_code == 200
    body = by_name.json()
    assert body["total"] >= 1
    item = body["items"][0]
    assert item["code"] == "01279"
    assert item["name"].startswith("VERAPAMIL")
    assert item["insured"] == "است"
    assert item["price_without_subsidy_rial"] == 19437

    by_code = client.get("/api/v1/drugs", params={"q": "۰۱۲۷۹", "limit": 8})
    assert by_code.status_code == 200
    assert any(row["code"] == "01279" for row in by_code.json()["items"])

    missing = client.get("/api/v1/drugs", params={"q": "not-a-drug", "limit": 8})
    assert missing.status_code == 200
    assert missing.json()["items"] == []
