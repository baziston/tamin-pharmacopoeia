"""تست‌های سرویس FastAPI فارماکوپه (روی پایگاه دادهٔ موقت)."""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from api.main import app  # noqa: E402

DRUG_COLS = (
    "code,name,name_norm,shape,insured,hospital_only,office_presence,"
    "dossier_required,prescribe_cap,prescribe_cap_num,special_disease,"
    "barcode_required,e_prescription_only,price_without_subsidy,"
    "org_share_percent,gov_subsidy,org_accepted_total,first_seen_run,"
    "last_seen_run,updated_at"
)


def _seed(db: Path) -> None:
    con = sqlite3.connect(db)
    con.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    con.execute(
        "INSERT INTO crawl_run (started_at, finished_at, source_url, page_last_update,"
        " reported_rows, scraped_rows, rows_seen, duplicate_rows, conflict_rows,"
        " status, note) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        ("2026-12-26T03:17:00+00:00", "2026-12-26T03:20:00+00:00", "https://x",
         "S-5", 2, 2, 2, 0, 0, "ok", None),
    )
    con.executemany(
        f"INSERT INTO drug ({DRUG_COLS}) VALUES ({','.join('?' * 20)})",
        [
            ("01279", "VERAPAMIL HYDROCHLORIDE 40 mg TABLET ORAL 40MG TABLET",
             "verapamil hydrochloride 40 mg tablet oral 40mg tablet", "TABLET",
             "است", 0, 0, 0, "300", 300.0, 0, 0, 0, 19437, 70.0, 1563, 21000,
             1, 1, "2026-12-26T03:20:00+00:00"),
            ("01280", "VERAPAMIL HYDROCHLORIDE 2.5 mg/1mL 2 mL INJECTION",
             "verapamil hydrochloride 2.5 mg/1ml 2 ml injection", "INJECTION",
             "است", 0, 0, 0, "10", 10.0, 0, 0, 0, 2500000, 70.0, 290000, 2790000,
             1, 1, "2026-12-26T03:20:00+00:00"),
        ],
    )
    con.execute("INSERT INTO specialty (code, name, name_norm) VALUES (?,?,?)",
                ("1001", "قلب و عروق", "قلب و عروق"))
    con.execute("INSERT INTO specialty (code, name, name_norm) VALUES (?,?,?)",
                ("1002", "پزشکی عمومی", "پزشکی عمومی"))
    con.execute(
        "INSERT INTO drug_specialty (drug_code, specialty_code, relation, status,"
        " status_date, run_id) VALUES (?,?,?,?,?,?)",
        ("01279", "1001", "related", "فعال", "1404/01/01", 1),
    )
    con.execute(
        "INSERT INTO drug_specialty (drug_code, specialty_code, relation, status,"
        " status_date, run_id) VALUES (?,?,?,?,?,?)",
        ("01279", "1002", "non_related", "فعال", "1404/01/01", 1),
    )
    con.commit()
    con.close()


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db = tmp_path / "tamin.db"
    _seed(db)
    monkeypatch.setenv("TAMIN_DB", str(db))
    return TestClient(app)


def test_root_points_to_docs(client):
    r = client.get("/")
    assert r.status_code == 200
    assert r.json()["مستندات"] == "/docs"


def test_openapi_docs_available(client):
    assert client.get("/docs").status_code == 200
    assert client.get("/openapi.json").status_code == 200


def test_search_by_name(client):
    r = client.get("/api/v1/drugs", params={"q": "verapamil"})
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 2
    assert {i["code"] for i in body["items"]} == {"01279", "01280"}


def test_search_by_code_with_persian_digits(client):
    r = client.get("/api/v1/drugs", params={"q": "۰۱۲۷۹"})
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 1
    assert body["items"][0]["code"] == "01279"


def test_search_pagination(client):
    r = client.get("/api/v1/drugs", params={"q": "verapamil", "limit": 1, "offset": 1})
    body = r.json()
    assert body["total"] == 2 and len(body["items"]) == 1


def test_search_no_result(client):
    r = client.get("/api/v1/drugs", params={"q": "چیزیکهنیست"})
    assert r.status_code == 200
    assert r.json()["total"] == 0


def test_drug_detail_rial_and_specialties(client):
    r = client.get("/api/v1/drugs/01279")
    assert r.status_code == 200
    d = r.json()
    assert d["name"].startswith("VERAPAMIL")
    assert d["price_without_subsidy_rial"] == 19437
    assert d["org_accepted_total_rial"] == 21000
    assert d["hospital_only"] is False
    assert [s["name"] for s in d["specialties_related"]] == ["قلب و عروق"]
    assert [s["name"] for s in d["specialties_non_related"]] == ["پزشکی عمومی"]


def test_drug_detail_404_persian(client):
    r = client.get("/api/v1/drugs/99999")
    assert r.status_code == 404
    assert r.json()["detail"] == "دارویی با این کد پیدا نشد"


def test_latest_run_and_quality(client):
    r = client.get("/api/v1/runs/latest")
    assert r.status_code == 200
    b = r.json()
    assert b["run_id"] == 1
    assert b["reported_rows"] == 2 and b["rows_seen"] == 2
    assert b["quality"]["complete"] is True
    assert b["quality"]["missing_rows"] == 0
    assert b["page_last_update"] == "S-5"


def test_empty_database_is_created_and_answers(tmp_path, monkeypatch):
    db = tmp_path / "new.db"
    monkeypatch.setenv("TAMIN_DB", str(db))
    c = TestClient(app)
    assert c.get("/api/v1/drugs", params={"q": "x"}).json()["total"] == 0
    r = c.get("/api/v1/runs/latest")
    assert r.status_code == 404
    assert r.json()["detail"] == "هنوز هیچ اجرای استخراجی ثبت نشده است"
    assert db.exists()
