"""تست‌های واحد برای توابع تجزیه و ذخیره‌سازی tamin_scrape.

اجرا:  python -m pytest tests -q
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scraper"))

import tamin_scrape as ts  # noqa: E402


# --------------------------------------------------------------------------- #
# نرمال‌سازی فارسی/عربی
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("text,expected", [
    ("نيست", 0), ("نیست", 0), ("خير", 0), ("خیر", 0), ("ندارد", 0),
    ("است", 1), ("بله", 1), ("دارد", 1),
    ("", None), ("-", None), ("چیز دیگر", None),
])
def test_yn_both_y_and_k_forms(text, expected):
    assert ts.yn(text) == expected


def test_to_int_normalizes_digits_and_separators():
    assert ts.to_int("694800") == 694800
    assert ts.to_int("٦٩٤٬٨٠٠") == 694800
    assert ts.to_int("۱,۲۳۴") == 1234
    assert ts.to_int("نيست") is None
    assert ts.to_int("نیست") is None
    assert ts.to_int("") is None


def test_to_float_percent():
    assert ts.to_float("70%") == 70.0
    assert ts.to_float("۰") == 0.0
    assert ts.to_float("طبق ضوابط") is None


# --------------------------------------------------------------------------- #
# تجزیهٔ پاسخ DevExpress بدون eval
# --------------------------------------------------------------------------- #
def test_parse_dx_payload_literal():
    obj = ts.parse_dx_payload("{'result':'<div>x</div>','id':'1'}")
    assert obj["result"] == "<div>x</div>"


def test_parse_dx_payload_with_null_and_escapes():
    payload = r"{'result':'<input name=\"a\" value=\"a+b=c\">\\n<div>','id':null}"
    obj = ts.parse_dx_payload(payload)
    assert '<input name="a" value="a+b=c">' in obj["result"]


def test_parse_dx_payload_rejects_code_execution():
    with pytest.raises(ValueError):
        ts.parse_dx_payload("__import__('os').system('echo hi')")


# --------------------------------------------------------------------------- #
# تجزیهٔ گرید
# --------------------------------------------------------------------------- #
def _row(cells, row_id="ctl00_x_DXDataRow0"):
    tds = "".join(f"<td>{c}</td>" for c in cells)
    return f'<table><tr id="{row_id}">{tds}</tr></table>'


def test_parse_grid_valid_row_and_meta():
    cells = ["01279", "VERAPAMIL 40 mg TABLET ORAL 40MG TABLET", "است",
             "نیست", "خير", "خير", "300", "نيست", "خير", "نیست",
             "19437", "70%", "1563", "21000", "", ""]
    html = _row(cells) + "<div>صفحه 3 از 260 (2599 ردیف)</div>"
    rows, meta = ts.parse_grid(html)
    assert meta == (3, 260, 2599)
    assert len(rows) == 1
    r = rows[0]
    assert r["code"] == "01279"
    assert r["shape"] == "TABLET"
    assert r["hospital_only"] == 0
    assert r["price_without_subsidy"] == 19437
    assert r["org_share_percent"] == 70.0
    assert r["prescribe_cap_num"] == 300.0


def test_parse_grid_accepts_any_numeric_code_length():
    cells = ["7", "DRUG 1 mg TABLET", "است", "نیست", "خير", "خير",
             "10", "نيست", "خير", "نیست", "100", "70%", "30", "130", "", ""]
    rows, _ = ts.parse_grid(_row(cells))
    assert rows and rows[0]["code"] == "7"


def test_parse_grid_skips_empty_row():
    cells = ["", "جمع"] + [""] * 12
    rows, meta = ts.parse_grid(_row(cells))
    assert rows == [] and meta is None


# --------------------------------------------------------------------------- #
# جمع‌آوری ردیف‌ها و شمارش کامل بودن
# --------------------------------------------------------------------------- #
def _rec(code, price=100, name="X TABLET"):
    return {"code": code, "name": name, "name_norm": name.lower(),
            "shape": "TABLET", "insured": "است", "hospital_only": 0,
            "office_presence": 0, "dossier_required": 0, "prescribe_cap": "10",
            "prescribe_cap_num": 10.0, "special_disease": 0,
            "barcode_required": 0, "e_prescription_only": 0,
            "price_without_subsidy": price, "org_share_percent": 70.0,
            "gov_subsidy": 0, "org_accepted_total": price}


def test_collector_counts_duplicates_and_conflicts():
    c = ts.RowCollector()
    c.add([_rec("1"), _rec("2"), _rec("2")])        # تکرار یکسان
    c.add([_rec("3", 100), _rec("3", 200)])          # تعارض
    assert c.rows_seen == 5
    assert len(c.by_code) == 3
    assert c.duplicate_rows == 1
    assert c.conflict_rows == 1
    assert c.by_code["3"]["price_without_subsidy"] == 100  # رکورد اول


def _fresh_db(tmp_path):
    return ts.open_db(tmp_path / "t.db")


def test_save_run_ok_only_when_all_rows_seen(tmp_path):
    con = _fresh_db(tmp_path)
    run_id = con.execute(
        "INSERT INTO crawl_run (started_at, source_url) VALUES (?,?)",
        (ts.now_iso(), "x")).lastrowid
    drugs = [_rec("1"), _rec("2")]
    st = ts.save_run(con, run_id, drugs, "S-5", 2,
                     stats={"rows_seen": 2, "duplicate_rows": 0, "conflict_rows": 0})
    assert st == "ok"


def test_save_run_partial_when_short_or_sample(tmp_path):
    con = _fresh_db(tmp_path)
    rid = con.execute(
        "INSERT INTO crawl_run (started_at, source_url) VALUES (?,?)",
        (ts.now_iso(), "x")).lastrowid
    d = [_rec("1")]
    assert ts.save_run(con, rid, d, "S-5", 2599,
                       stats={"rows_seen": 1}) == "partial"
    rid2 = con.execute(
        "INSERT INTO crawl_run (started_at, source_url) VALUES (?,?)",
        (ts.now_iso(), "x")).lastrowid
    assert ts.save_run(con, rid2, d, "S-5", 1, stats={"rows_seen": 1},
                       sample=True) == "partial"


def test_save_run_ok_despite_duplicate_codes(tmp_path):
    """اگر سایت ۱۰ ردیف اعلام کند و ۲ ردیف تکراری باشد، ۸ کد یکتا کافی است."""
    con = _fresh_db(tmp_path)
    rid = con.execute(
        "INSERT INTO crawl_run (started_at, source_url) VALUES (?,?)",
        (ts.now_iso(), "x")).lastrowid
    drugs = [_rec(str(i)) for i in range(8)]
    st = ts.save_run(con, rid, drugs, "S-5", 10,
                     stats={"rows_seen": 10, "duplicate_rows": 2, "conflict_rows": 0})
    assert st == "ok"
    row = con.execute("SELECT * FROM crawl_run WHERE run_id=?", (rid,)).fetchone()
    assert row["scraped_rows"] == 8 and row["rows_seen"] == 10


def test_quality_report(tmp_path):
    p = ts.write_quality_report(tmp_path, 7, {
        "reported_rows": 2599, "rows_seen": 2599, "unique_codes": 2590,
        "duplicate_rows": 5, "conflict_rows": 4, "pages_read": 260,
        "pages_total": 260,
        "conflicts": [{"code": "123", "name": "X", "fields": ["price"]}],
    })
    text = p.read_text(encoding="utf-8")
    assert "اجرای #7" in text and "2599" in text and "123" in text
