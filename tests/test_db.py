"""تست‌های مدل‌ها، مهاجرت Alembic و انتقال SQLite → PostgreSQL."""
from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from db.transfer import (  # noqa: E402
    TABLES,
    TransferError,
    run_migrations,
    sqlite_url,
    transfer,
    verify,
)

DRUG_COLS = (
    "code,name,name_norm,shape,insured,hospital_only,office_presence,"
    "dossier_required,prescribe_cap,prescribe_cap_num,special_disease,"
    "barcode_required,e_prescription_only,price_without_subsidy,"
    "org_share_percent,gov_subsidy,org_accepted_total,first_seen_run,"
    "last_seen_run,updated_at"
)


def seed_source(path: Path) -> None:
    con = sqlite3.connect(path)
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
            ("01279", "VERAPAMIL 40 mg TABLET", "verapamil 40 mg tablet", "TABLET",
             "است", 0, 0, 0, "300", 300.0, 0, 0, 0, 19437, 70.0, 1563, 21000,
             1, 1, "2026-12-26T03:20:00+00:00"),
            ("01280", "VERAPAMIL INJECTION", "verapamil injection", "INJECTION",
             "است", 0, 0, 0, "10", 10.0, 0, 0, 0, 2500000, 70.0, 290000, 2790000,
             1, 1, "2026-12-26T03:20:00+00:00"),
        ],
    )
    con.execute("INSERT INTO specialty (code, name, name_norm) VALUES (?,?,?)",
                ("1001", "قلب و عروق", "قلب و عروق"))
    con.execute(
        "INSERT INTO drug_specialty (drug_code, specialty_code, relation, status,"
        " status_date, run_id) VALUES (?,?,?,?,?,?)",
        ("01279", "1001", "related", "فعال", "1404/01/01", 1),
    )
    con.execute(
        "INSERT INTO codebook (run_id, list_name, value, label) VALUES (?,?,?,?)",
        (1, "cmbBimeh", "1", "است"),
    )
    con.commit()
    con.close()


def test_alembic_upgrade_head_creates_tables(tmp_path):
    db = tmp_path / "migrated.db"
    run_migrations(sqlite_url(db))
    con = sqlite3.connect(db)
    names = {r[0] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    con.close()
    assert set(TABLES) <= names
    assert "alembic_version" in names


def test_transfer_sqlite_to_sqlite_and_verify(tmp_path):
    src = tmp_path / "src.db"
    seed_source(src)
    dst = tmp_path / "dst.db"
    run_migrations(sqlite_url(dst))

    counts = transfer(sqlite_url(src), sqlite_url(dst))
    assert counts == {"crawl_run": 1, "drug": 2, "specialty": 1,
                      "drug_snapshot": 0, "drug_specialty": 1, "codebook": 1}
    assert verify(sqlite_url(src), sqlite_url(dst)) == counts

    # اجرای دوباره باید همان نتیجه را بدهد (پاک‌کردن و درج مجدد)
    again = transfer(sqlite_url(src), sqlite_url(dst))
    assert again == counts


def test_verify_detects_difference(tmp_path):
    src = tmp_path / "src.db"
    seed_source(src)
    dst = tmp_path / "dst.db"
    run_migrations(sqlite_url(dst))
    transfer(sqlite_url(src), sqlite_url(dst))

    con = sqlite3.connect(dst)
    con.execute("UPDATE drug SET price_without_subsidy = 1 WHERE code = '01279'")
    con.commit()
    con.close()
    with pytest.raises(TransferError):
        verify(sqlite_url(src), sqlite_url(dst))


def test_transfer_refuses_missing_source_tables(tmp_path):
    src = tmp_path / "empty.db"
    sqlite3.connect(src).close()
    dst = tmp_path / "dst.db"
    with pytest.raises(TransferError):
        transfer(sqlite_url(src), sqlite_url(dst))


PG_URL = os.environ.get("TEST_DATABASE_URL")


@pytest.mark.skipif(not PG_URL, reason="TEST_DATABASE_URL تنظیم نشده است")
def test_transfer_to_postgres(tmp_path):
    assert PG_URL
    eng = create_engine(PG_URL)
    with eng.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    eng.dispose()

    src = tmp_path / "src.db"
    seed_source(src)

    run_migrations(PG_URL)
    counts = transfer(sqlite_url(src), PG_URL)
    assert counts["drug"] == 2 and counts["crawl_run"] == 1
    assert verify(sqlite_url(src), PG_URL) == counts

    # دنبالهٔ run_id باید جلو رفته باشد تا درج بعدی تصادم نکند
    eng = create_engine(PG_URL)
    with eng.begin() as conn:
        conn.execute(text(
            "INSERT INTO crawl_run (started_at, source_url) VALUES ('2027-01-01', 'u')"
        ))
        new_id = conn.execute(text("SELECT MAX(run_id) FROM crawl_run")).scalar()
    eng.dispose()
    assert new_id == 2
