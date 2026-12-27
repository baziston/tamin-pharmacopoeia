"""
tamin_scrape.py — استخراج کامل فارماکوپه دارویی معاونت درمان تأمین اجتماعی
================================================================================

منبع: https://darman.tamin.ir/Forms/Public/Druglist.aspx

این اسکریپت کل لیست داروها (حدود ۲۶۰۰ ردیف / ۲۶۰ صفحه) را می‌خواند و در یک
پایگاه داده SQLite می‌ریزد؛ هر اجرا یک «عکس» (snapshot) می‌سازد تا تفاوت‌ها
(دلتا) بین دو اجرا قابل محاسبه باشد.

پروتکل سایت (ASP.NET WebForms + DevExpress) که با آزمون واقعی تأیید شده:

  1) GET  Druglist.aspx                       -> __VIEWSTATE و بقیه فیلدهای مخفی
  2) POST btnSearch (فیلترها خالی)            -> صفحهٔ ۱ و ۱۲ ردیف
  3) POST __CALLBACKID=ctl00$...$Grd_Dr
          __CALLBACKPARAM=c0:GB|20;12|PAGERONCLICK3|PBN;
     پاسخ به شکل  /*DX*/({'result':'<div ...>','id':'...'});
     ⚠ نکتهٔ حیاتی: در HTML برگشتی یک input مخفی به نام
        ctl00$ContentPlaceHolder1$Grd_Dr$CallbackState
     هست؛ مقدار آن باید جایگزین مقدار فعلی در فرم شود، وگرنه درخواست بعدی
     همیشه همان صفحهٔ دوم را برمی‌گرداند. با این کار، «بعدی» واقعاً جلو می‌رود.
  4) شمارهٔ واقعی صفحه همیشه از متن «صفحه X از Y (Z ردیف)» داخل پاسخ خوانده
     می‌شود، نه از شمارندهٔ محلی.

پرش مستقیم به یک صفحه در عمل قابل‌اعتماد نیست (PN به stateٔ درست گره خورده)؛
پس اسکریپت همیشه از صفحهٔ ۱ شروع می‌کند و اگر بازه خواسته شود، ردیف‌ها را
هنگام عبور فیلتر می‌کند.

اجرا:
    pip install -r requirements.txt
    python tamin_scrape.py                              # کل کاتالوگ (~۲۶۰ صفحه)
    python tamin_scrape.py --pages 1-3                  # فقط چند صفحه (آزمایشی)
    python tamin_scrape.py --filter txtDrugName=ATORVASTATIN
    python tamin_scrape.py --filter cmbBarcodeFlag=2    # فقط داروهای نیازمند بارکد
    python tamin_scrape.py --with-specialties           # + تخصص‌های هر دارو (کندتر)

خروجی:
    data/tamin.db          پایگاه داده SQLite
    data/drugs.csv         آخرین وضعیت کاتالوگ
    data/delta.csv         فقط تغییرات نسبت به اجرای قبلی
    data/delta.md          گزارش خوانا از تغییرات
    data/codebook.json     مقادیر مجاز فیلترها
"""

from __future__ import annotations

import argparse
import ast
import csv
import json
import re
import sqlite3
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

import requests
from bs4 import BeautifulSoup

BASE = "https://darman.tamin.ir/Forms/Public/Druglist.aspx"
SPEC_URL = "https://darman.tamin.ir/Forms/Public/DrugSpecList.aspx"

CBID = "ctl00$ContentPlaceHolder1$Grd_Dr"
STATE_KEY = "ctl00$ContentPlaceHolder1$Grd_Dr$CallbackState"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "fa-IR,fa;q=0.9,en;q=0.8",
    "Referer": BASE,
}

PAGE_OF_RE = re.compile(
    r"صفحه\s*(\d+)\s*از\s*(\d+)\s*\(\s*([\d,]+)\s*ردیف\s*\)")
DX_RE = re.compile(r"/\*DX\*/\s*\((.*)\)\s*;?\s*$", re.S)
CODE_RE = re.compile(r"^\d{1,8}$")

# مرحلهٔ جاری اجرا — در گزارش خطا (data/error.txt) نوشته می‌شود.
STAGE = "شروع"


def set_stage(name: str) -> None:
    global STAGE
    STAGE = name


# --------------------------------------------------------------------------- #
# کمک‌تابع‌ها
# --------------------------------------------------------------------------- #
def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


# ارقام فارسی/عربی و حرف عربی «ي» به شکل لاتین/فارسی یکدست می‌شوند.
_FA_TRANS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩ي", "01234567890123456789ی")


def norm_fa(text: str) -> str:
    return (text or "").translate(_FA_TRANS).strip()


def to_int(text: str):
    t = norm_fa(text)
    if not t or t in {"-", "نیست", "خیر"}:
        return None
    t = t.replace(",", "").replace("٬", "")
    try:
        return int(float(t))
    except ValueError:
        return None


def to_float(text: str):
    t = norm_fa(text).rstrip("%").replace(",", "")
    if not t or t in {"-", "نیست", "خیر"}:
        return None
    try:
        return float(t)
    except ValueError:
        return None


def yn(text: str):
    """'است' / 'بله' -> 1 ، 'نیست' / 'خیر' -> 0 ، سایر -> None"""
    t = norm_fa(text)
    if t in {"است", "بله", "دارد"}:
        return 1
    if t in {"نیست", "خیر", "ندارد"}:
        return 0
    return None


def _extract_js_string(payload: str, key: str) -> str | None:
    """استخراج امن مقدار رشته‌ای یک کلید از پاسخ JS بدون eval."""
    m = re.search(r"['\"]" + re.escape(key) + r"['\"]\s*:\s*(['\"])", payload)
    if not m:
        return None
    quote = m.group(1)
    i = m.end()
    buf: list[str] = []
    n = len(payload)
    escapes = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f",
               "0": "\0", "'": "'", '"': '"', "\\": "\\", "/": "/"}
    while i < n:
        ch = payload[i]
        if ch == "\\" and i + 1 < n:
            nxt = payload[i + 1]
            if nxt == "u" and i + 5 < n:
                try:
                    buf.append(chr(int(payload[i + 2:i + 6], 16)))
                    i += 6
                    continue
                except ValueError:
                    pass
            if nxt == "x" and i + 3 < n:
                try:
                    buf.append(chr(int(payload[i + 2:i + 4], 16)))
                    i += 4
                    continue
                except ValueError:
                    pass
            buf.append(escapes.get(nxt, nxt))
            i += 2
            continue
        if ch == quote:
            return "".join(buf)
        buf.append(ch)
        i += 1
    return None


def parse_dx_payload(payload: str) -> dict:
    """تجزیهٔ پاسخ DevExpress /*DX*/(...) بدون eval.

    ابتدا با ast.literal_eval (امن) و اگر نامعتبر بود (مثلاً null در پاسخ)
    با استخراج رشته‌های کلیدهای result/id.
    """
    try:
        obj = ast.literal_eval(payload)
        if isinstance(obj, dict):
            return obj
    except (ValueError, SyntaxError):
        pass
    out: dict[str, str] = {}
    for key in ("result", "id"):
        val = _extract_js_string(payload, key)
        if val is not None:
            out[key] = val
    if "result" not in out:
        raise ValueError("پاسخ callback قابل تجزیه نبود")
    return out


def shape_of(name: str):
    """شکل دارو از آخرین واژهٔ نام دارو: '... TABLET ORAL 10MG TABLET' -> TABLET"""
    tokens = (name or "").split()
    return tokens[-1].upper() if tokens else None


def norm_name(name: str) -> str:
    return re.sub(r"\s+", " ", (name or "")).strip().lower()


# --------------------------------------------------------------------------- #
# کلاینت سایت
# --------------------------------------------------------------------------- #
class TaminClient:
    def __init__(self, delay: float = 0.35, timeout: int = 45, retries: int = 4):
        self.s = requests.Session()
        self.s.headers.update(HEADERS)
        self.delay = delay
        self.timeout = timeout
        self.retries = retries
        self.hidden: dict[str, str] = {}
        self.selects: dict[str, str] = {}
        self.last_request: str | None = None
        self.last_status: int | str | None = None

    # --- لایهٔ شبکه ------------------------------------------------------- #
    def _req(self, method: str, url: str, **kw):
        last = None
        self.last_request = f"{method} {url}"
        for attempt in range(self.retries):
            try:
                r = self.s.request(method, url, timeout=self.timeout, **kw)
                self.last_status = r.status_code
                if r.status_code in (200, 302):
                    time.sleep(self.delay)
                    return r
                last = f"HTTP {r.status_code}"
            except requests.RequestException as exc:      # شبکه قطع/کند
                self.last_status = type(exc).__name__
                last = repr(exc)
            time.sleep(min(2 ** attempt, 15))
        raise RuntimeError(f"{method} {url} ناموفق: {last}")

    # --- فرم ASP.NET ------------------------------------------------------ #
    def _absorb_form(self, html: str):
        """فیلدهای مخفی و select‌ها را از یک صفحهٔ کامل برمی‌دارد."""
        soup = BeautifulSoup(html, "lxml")
        self.hidden = {}
        for inp in soup.select("input[name]"):
            if inp.get("type") in {"button", "submit", "image"}:
                continue
            self.hidden[inp["name"]] = inp.get("value", "")
        self.selects = {}
        for sel in soup.select("select[name]"):
            chosen = None
            for opt in sel.select("option"):
                if opt.has_attr("selected"):
                    chosen = opt.get("value", "")
                    break
            if chosen is None:
                first = sel.select_one("option")
                chosen = first.get("value", "") if first else ""
            self.selects[sel["name"]] = chosen

    def codebook(self, html: str) -> dict[str, list[dict]]:
        soup = BeautifulSoup(html, "lxml")
        out: dict[str, list[dict]] = {}
        for sel in soup.select("select[name]"):
            out[sel["name"]] = [
                {"value": o.get("value", ""), "label": o.get_text(strip=True)}
                for o in sel.select("option")
            ]
        return out

    def _payload(self, extra: dict[str, str] | None = None) -> str:
        from urllib.parse import urlencode

        # همهٔ فیلدهای مخفی و select‌ها همان‌طور که مرورگر می‌فرستد، بدون دست‌کاری؛
        # تنها __CALLBACKID/__CALLBACKPARAM در زمان callback اضافه می‌شوند.
        data: dict[str, str] = {}
        data.update(self.selects)
        data.update(self.hidden)
        if extra:
            data.update(extra)
        return urlencode(data, encoding="utf-8")

    # --- گام‌ها ----------------------------------------------------------- #
    def open(self) -> str:
        r = self._req("GET", BASE)
        html = r.text
        self._absorb_form(html)
        return html

    def search(self, **filters: str) -> requests.Response:
        """دکمهٔ «جستجو» — فیلترها به شکل txtDrugName=... داده می‌شوند."""
        extra = {"__EVENTTARGET": "ctl00$ContentPlaceHolder1$btnSearch",
                 "__EVENTARGUMENT": ""}
        for key, value in filters.items():
            extra[f"ctl00$ContentPlaceHolder1${key}"] = value
        r = self._req("POST", BASE, data=self._payload(extra),
                      headers={"Content-Type": "application/x-www-form-urlencoded"})
        self._absorb_form(r.text)
        return r

    def grid_callback(self, param: str) -> tuple[str, str | None]:
        """یک callback گرید DevExpress.

        برمی‌گرداند (html_table, new_callback_state). مقدار state باید در فرم
        جایگزین شود، وگرنه صفحه عوض نمی‌شود.
        """
        extra = {
            "__CALLBACKID": CBID,
            "__CALLBACKPARAM": param,
        }
        r = self._req("POST", BASE, data=self._payload(extra),
                      headers={"Content-Type": "application/x-www-form-urlencoded"})
        txt = r.text
        if len(txt) < 200:
            raise RuntimeError(f"callback رد شد: {txt[:80]!r}")
        m = DX_RE.search(txt)
        if not m:
            raise RuntimeError("پاسخ callback قابل تجزیه نبود")
        # پاسخ DevExpress با ' ساخته شده و JSON معتبر نیست؛ تجزیهٔ امن بدون
        # eval در parse_dx_payload انجام می‌شود.
        payload = m.group(1)
        try:
            obj = parse_dx_payload(payload)
        except ValueError as exc:
            raise RuntimeError(f"پاسخ callback قابل تجزیه نبود: {exc}") from exc
        result = obj.get("result", "")

        new_state = None
        state_el = BeautifulSoup(result, "lxml").find("input", {"name": STATE_KEY})
        if state_el is not None:
            # BS4 موجودیت‌های HTML را هم درست باز می‌کند؛ مهم است چون state
            # base64 است و می‌تواند + و = داشته باشد.
            new_state = state_el.get("value", "")
        return result, new_state

    # --- تخصص‌ها ---------------------------------------------------------- #
    def specialties(self, drug_code: str) -> dict[str, list[dict]]:
        """تخصص‌های مرتبط/نامرتبط یک دارو از DrugSpecList.aspx.

        صفحه‌بندی این گرید با callback param «5,Pgr:{page*10},» کار می‌کند
        (Pgr:10 = صفحهٔ ۱ ، Pgr:20 = صفحهٔ ۲ ، ...). تا وقتی صفحهٔ بعد ردیف
        تازه بدهد ادامه می‌دهیم.
        """
        out: dict[str, list[dict]] = {"related": [], "non_related": []}
        for flag, key in (("no", "related"), ("yes", "non_related")):
            url = f"{SPEC_URL}?Non={flag}&dc={drug_code}"
            try:
                r = self._req("GET", url)
            except RuntimeError:
                continue
            first_rows, _ = self._parse_spec(r.text)
            if not first_rows:
                continue
            out[key].extend(first_rows)

            soup = BeautifulSoup(r.text, "lxml")
            hidden = {i["name"]: i.get("value", "")
                      for i in soup.select("input[name]")}

            page = 2
            while page <= 60:                       # سقف ایمنی
                data = dict(hidden)
                data["__CALLBACKID"] = "Grd_SpecLst"
                data["__CALLBACKPARAM"] = f"5,Pgr:{page * 10},"
                try:
                    rr = self._req("POST", url, data=data,
                                   headers={"Content-Type":
                                            "application/x-www-form-urlencoded"})
                except RuntimeError:
                    break
                rows, _ = self._parse_spec(rr.text)
                if not rows:
                    break
                out[key].extend(rows)
                page += 1
        return out

    @staticmethod
    def _parse_spec(html: str) -> tuple[list[dict], int]:
        soup = BeautifulSoup(html, "lxml")
        rows = []
        for tr in soup.select("tr"):
            cells = [td.get_text(strip=True) for td in tr.find_all("td", recursive=False)]
            if len(cells) >= 3 and re.fullmatch(r"\d{4,6}", cells[0] or ""):
                rows.append({
                    "code": cells[0],
                    "name": cells[1],
                    "status": cells[2] if len(cells) > 2 else "",
                    "status_date": cells[3] if len(cells) > 3 else "",
                })
        return rows, len(rows)


# --------------------------------------------------------------------------- #
# تجزیهٔ گرید
# --------------------------------------------------------------------------- #
def parse_grid(html: str) -> tuple[list[dict], tuple[int, int, int] | None]:
    soup = BeautifulSoup(html, "lxml")
    rows: list[dict] = []

    for tr in soup.select("tr[id*='DXDataRow']"):
        cells = tr.find_all("td", recursive=False)
        if len(cells) < 14:
            continue
        raw = [c.get_text(" ", strip=True) for c in cells]
        if not CODE_RE.match(raw[0] or ""):
            continue          # ردیف خالی / جمع‌بندی
        rows.append({
            "code": raw[0],
            "name": raw[1],
            "name_norm": norm_name(raw[1]),
            "shape": shape_of(raw[1]),
            "insured": raw[2],
            "hospital_only": yn(raw[3]),
            "office_presence": yn(raw[4]),
            "dossier_required": yn(raw[5]),
            "prescribe_cap": raw[6],
            "prescribe_cap_num": to_float(raw[6]) if not re.search(r"[^\d.,]", raw[6] or "") else None,
            "special_disease": yn(raw[7]),
            "barcode_required": yn(raw[8]),
            "e_prescription_only": yn(raw[9]),
            "price_without_subsidy": to_int(raw[10]),
            "org_share_percent": to_float(raw[11]),
            "gov_subsidy": to_int(raw[12]),
            "org_accepted_total": to_int(raw[13]),
        })

    m = PAGE_OF_RE.search(soup.get_text(" ", strip=True))
    meta = (int(m.group(1)), int(m.group(2)), int(m.group(3).replace(",", ""))) if m else None
    return rows, meta


# --------------------------------------------------------------------------- #
# پایگاه داده
# --------------------------------------------------------------------------- #
DDL = next(
    (p for p in (Path(__file__).with_name("schema.sql"),
                 Path(__file__).resolve().parent.parent / "schema.sql")
     if p.exists()),
    None,
)


def open_db(path: Path) -> sqlite3.Connection:
    if DDL is None:
        raise FileNotFoundError("schema.sql پیدا نشد (باید کنار اسکریپت یا در ریشهٔ مخزن باشد)")
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.executescript(DDL.read_text(encoding="utf-8"))
    _migrate(con)
    return con


def _migrate(con: sqlite3.Connection) -> None:
    """ستون‌های تازهٔ crawl_run را به دیتابیس‌های قدیمی اضافه می‌کند."""
    have = {r["name"] for r in con.execute("PRAGMA table_info(crawl_run)")}
    for col, ddl in (
        ("rows_seen", "INTEGER DEFAULT 0"),
        ("duplicate_rows", "INTEGER DEFAULT 0"),
        ("conflict_rows", "INTEGER DEFAULT 0"),
    ):
        if col not in have:
            con.execute(f"ALTER TABLE crawl_run ADD COLUMN {col} {ddl}")
    con.commit()


SNAP_FIELDS = [
    "code", "name", "insured", "hospital_only", "office_presence",
    "dossier_required", "prescribe_cap", "special_disease", "barcode_required",
    "e_prescription_only", "price_without_subsidy", "org_share_percent",
    "gov_subsidy", "org_accepted_total",
]


class RowCollector:
    """ردیف‌های خوانده‌شده را بر اساس کد دارو جمع می‌کند.

    سایت تعداد «ردیف» را اعلام می‌کند، نه تعداد کد یکتا. اگر یک کد بیش از
    یک بار با محتوای یکسان آمده باشد فقط یک بار ذخیره می‌شود؛ اگر محتوایش
    متفاوت باشد، مغایرت ثبت می‌شود (رکورد اول نگه داشته می‌شود و در گزارش
    کیفیت داده می‌آید) تا هیچ ردیفی بی‌صدا حذف نشود.
    """

    def __init__(self):
        self.by_code: dict[str, dict] = {}
        self.rows_seen = 0
        self.duplicate_rows = 0
        self.conflicts: list[dict] = []

    def add(self, rows: list[dict]) -> None:
        for rec in rows:
            self.rows_seen += 1
            code = rec["code"]
            prev = self.by_code.get(code)
            if prev is None:
                self.by_code[code] = rec
                continue
            diff = [f for f in SNAP_FIELDS if prev.get(f) != rec.get(f)]
            if diff:
                self.conflicts.append({
                    "code": code,
                    "name": rec.get("name"),
                    "fields": diff,
                    "first": {f: prev.get(f) for f in diff},
                    "other": {f: rec.get(f) for f in diff},
                })
            else:
                self.duplicate_rows += 1

    @property
    def conflict_rows(self) -> int:
        return len(self.conflicts)


def save_run(con: sqlite3.Connection, run_id: int, drugs: list[dict],
             last_update: str | None, reported_rows: int | None,
             stats: dict | None = None, sample: bool = False):
    stats = stats or {}
    ts = now_iso()
    con.executemany(
        f"INSERT OR REPLACE INTO drug_snapshot (run_id,{','.join(SNAP_FIELDS)}) "
        f"VALUES (?,{','.join('?' * len(SNAP_FIELDS))})",
        [[run_id] + [d.get(f) for f in SNAP_FIELDS] for d in drugs],
    )
    for d in drugs:
        con.execute(
            """INSERT INTO drug (code,name,name_norm,shape,insured,hospital_only,
                     office_presence,dossier_required,prescribe_cap,prescribe_cap_num,
                     special_disease,barcode_required,e_prescription_only,
                     price_without_subsidy,org_share_percent,gov_subsidy,
                     org_accepted_total,first_seen_run,last_seen_run,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(code) DO UPDATE SET
                     name=excluded.name, name_norm=excluded.name_norm,
                     shape=excluded.shape, insured=excluded.insured,
                     hospital_only=excluded.hospital_only,
                     office_presence=excluded.office_presence,
                     dossier_required=excluded.dossier_required,
                     prescribe_cap=excluded.prescribe_cap,
                     prescribe_cap_num=excluded.prescribe_cap_num,
                     special_disease=excluded.special_disease,
                     barcode_required=excluded.barcode_required,
                     e_prescription_only=excluded.e_prescription_only,
                     price_without_subsidy=excluded.price_without_subsidy,
                     org_share_percent=excluded.org_share_percent,
                     gov_subsidy=excluded.gov_subsidy,
                     org_accepted_total=excluded.org_accepted_total,
                     last_seen_run=excluded.last_seen_run,
                     updated_at=excluded.updated_at""",
            [d.get("code"), d.get("name"), d.get("name_norm"), d.get("shape"),
             d.get("insured"), d.get("hospital_only"), d.get("office_presence"),
             d.get("dossier_required"), d.get("prescribe_cap"),
             d.get("prescribe_cap_num"), d.get("special_disease"),
             d.get("barcode_required"), d.get("e_prescription_only"),
             d.get("price_without_subsidy"), d.get("org_share_percent"),
             d.get("gov_subsidy"), d.get("org_accepted_total"),
             run_id, run_id, ts],
        )
    # فقط اجرای کاملی که تعداد ردیف‌های خوانده‌شده‌اش دقیقاً با عدد اعلام‌شدهٔ
    # سایت برابر است «ok» می‌شود؛ هر نمونه/فیلتر/کم‌خوانده «partial» است تا
    # دلتای بعدی پر از «داروی حذف‌شده» کاذب نشود.
    rows_seen = stats.get("rows_seen", len(drugs))
    if sample:
        status, note = "partial", "نمونه یا فیلترشده"
    elif not reported_rows:
        status, note = "partial", "عدد اعلام‌شدهٔ سایت خوانده نشد"
    elif rows_seen == reported_rows:
        status, note = "ok", None
    else:
        status = "partial"
        note = f"{rows_seen} ردیف از {reported_rows} ردیف اعلام‌شده خوانده شد"
    con.execute(
        "UPDATE crawl_run SET finished_at=?, page_last_update=?, reported_rows=?,"
        " scraped_rows=?, rows_seen=?, duplicate_rows=?, conflict_rows=?,"
        " status=?, note=? WHERE run_id=?",
        (ts, last_update, reported_rows, len(drugs), rows_seen,
         stats.get("duplicate_rows", 0), stats.get("conflict_rows", 0),
         status, note, run_id),
    )
    con.commit()
    return status


def export(con: sqlite3.Connection, out_dir: Path, current_run: int | None = None):
    out_dir.mkdir(parents=True, exist_ok=True)

    with open(out_dir / "drugs.csv", "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["کد دارو", "نام دارو", "شکل", "بیمه", "بیمارستانی",
                    "دفتر اسناد", "پرونده‌ای", "سقف تجویز", "صعب‌العلاج",
                    "ثبت بارکد", "فقط تجویز الکترونیک", "قیمت بدون یارانه",
                    "درصد سازمان", "یارانه دولت", "جمع مورد قبول سازمان"])
        for r in con.execute("SELECT * FROM drug ORDER BY code"):
            w.writerow([r["code"], r["name"], r["shape"], r["insured"],
                        r["hospital_only"], r["office_presence"],
                        r["dossier_required"], r["prescribe_cap"],
                        r["special_disease"], r["barcode_required"],
                        r["e_prescription_only"], r["price_without_subsidy"],
                        r["org_share_percent"], r["gov_subsidy"],
                        r["org_accepted_total"]])

    runs = [r["run_id"] for r in
            con.execute("SELECT run_id FROM crawl_run WHERE status='ok' "
                        "ORDER BY run_id DESC LIMIT 2")]

    # delta.md همیشه نوشته می‌شود تا مصرف‌کننده‌اش (n8n) هرگز فایل گم‌شده نبیند.
    if len(runs) < 2 or (current_run is not None and runs[0] != current_run):
        reason = ("این نخستین اجرای موفق است؛ چیزی برای مقایسه نیست." if len(runs) < 2
                  else "اجرای فعلی کامل نبود؛ دلتا ساخته نشد.")
        (out_dir / "delta.md").write_text(
            f"# گزارش تغییرات فارماکوپه\n\n{reason}\n", encoding="utf-8")
        (out_dir / "delta.csv").write_text(
            "نوع تغییر,کد,نام,قبلی,جدید\n", encoding="utf-8-sig")
        return None

    new, old = runs[0], runs[1]
    changes = []
    prev = {r["code"]: r for r in
            con.execute("SELECT * FROM drug_snapshot WHERE run_id=?", (old,))}
    cur = {r["code"]: r for r in
           con.execute("SELECT * FROM drug_snapshot WHERE run_id=?", (new,))}

    def add(kind, code, name, old_v, new_v):
        changes.append({"نوع تغییر": kind, "کد": code, "نام": name,
                        "قبلی": old_v, "جدید": new_v})

    for code in sorted(set(prev) | set(cur)):
        p, c = prev.get(code), cur.get(code)
        if p and not c:
            add("حذف از لیست", code, p["name"], "", "")
            continue
        if c and not p:
            add("داروی جدید", code, c["name"], "", c["price_without_subsidy"])
            continue
        if p["price_without_subsidy"] != c["price_without_subsidy"]:
            add("تغییر قیمت", code, c["name"],
                p["price_without_subsidy"], c["price_without_subsidy"])
        for fld, label in (("org_share_percent", "درصد سازمان"),
                           ("gov_subsidy", "یارانه دولت"),
                           ("insured", "وضعیت بیمه"),
                           ("prescribe_cap", "سقف تجویز"),
                           ("special_disease", "صعب‌العلاج"),
                           ("barcode_required", "ثبت بارکد"),
                           ("e_prescription_only", "فقط الکترونیک"),
                           ("dossier_required", "پرونده‌ای")):
            if p[fld] != c[fld]:
                add(f"تغییر {label}", code, c["name"], p[fld], c[fld])

    with open(out_dir / "delta.csv", "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=["نوع تغییر", "کد", "نام", "قبلی", "جدید"])
        w.writeheader()
        w.writerows(changes)

    lines = [f"# گزارش تغییرات فارماکوپه — اجرای {new} در برابر {old}", ""]
    if not changes:
        lines.append("هیچ تغییری ثبت نشد.")
    else:
        by_kind: dict[str, list] = {}
        for ch in changes:
            by_kind.setdefault(ch["نوع تغییر"], []).append(ch)
        for kind, items in sorted(by_kind.items(), key=lambda kv: -len(kv[1])):
            lines.append(f"## {kind} — {len(items)} مورد")
            for it in items[:400]:
                lines.append(f"- `{it['کد']}` {it['نام']}: {it['قبلی']} → {it['جدید']}")
            if len(items) > 400:
                lines.append(f"- … و {len(items) - 400} مورد دیگر (کامل در delta.csv)")
            lines.append("")
    (out_dir / "delta.md").write_text("\n".join(lines), encoding="utf-8")
    return changes


def write_quality_report(out_dir: Path, run_id: int, stats: dict) -> Path:
    """گزارش کیفیت داده: تطبیق ردیف‌های خوانده‌شده با عدد اعلام‌شدهٔ سایت."""
    out_dir.mkdir(parents=True, exist_ok=True)
    lines = [
        f"# گزارش کیفیت داده — اجرای #{run_id}",
        "",
        f"- زمان: {now_iso()}",
        f"- ردیف اعلام‌شدهٔ سایت: {stats.get('reported_rows')}",
        f"- ردیف خوانده‌شده (پیش از حذف تکراری): {stats.get('rows_seen', 0)}",
        f"- کد داروی یکتای ذخیره‌شده: {stats.get('unique_codes', 0)}",
        f"- ردیف تکراری با محتوای یکسان: {stats.get('duplicate_rows', 0)}",
        f"- کد تکراری با محتوای متفاوت (رکورد اول نگه داشته شد): {stats.get('conflict_rows', 0)}",
        f"- صفحه‌های خوانده‌شده: {stats.get('pages_read', 0)} از {stats.get('pages_total')}",
    ]
    conflicts = stats.get("conflicts") or []
    if conflicts:
        lines += ["", "## مغایرت‌های کد تکراری", ""]
        for c in conflicts[:200]:
            lines.append(f"- `{c['code']}` {c.get('name')}: فیلدهای متفاوت {', '.join(c['fields'])}")
        if len(conflicts) > 200:
            lines.append(f"- … و {len(conflicts) - 200} مورد دیگر")
    path = out_dir / "quality.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


# --------------------------------------------------------------------------- #
# اجرای اصلی
# --------------------------------------------------------------------------- #
def parse_pages(spec: str | None) -> tuple[int, int] | None:
    if not spec:
        return None
    if "-" in spec:
        a, b = spec.split("-", 1)
        return int(a), int(b)
    n = int(spec)
    return n, n


def crawl(client: TaminClient, page_range: tuple[int, int] | None,
          filters: dict[str, str], with_specialties: bool,
          progress=print):
    first_html = client.open()
    codebooks = client.codebook(first_html)
    last_update = None
    m = re.search(r"آخرین بروزرسانی\s*:\s*(\S+)",
                  BeautifulSoup(first_html, "lxml").get_text(" "))
    if m:
        last_update = m.group(1)

    r = client.search(**filters)
    rows, meta = parse_grid(r.text)
    if meta is None:
        raise RuntimeError("صفحهٔ نتیجه شناسایی نشد (متن «صفحه X از Y» پیدا نشد)")

    page_no, page_total, total_rows = meta
    progress(f"مجموع اعلام‌شدهٔ سایت: {total_rows} ردیف در {page_total} صفحه")

    lo, hi = page_range or (1, page_total)
    hi = min(hi, page_total)
    collector = RowCollector()
    pages_read = 0

    def take(batch):
        if lo <= page_no <= hi:
            collector.add(batch)

    take(rows)
    pages_read += 1

    stalled = 0
    while page_no < hi:
        try:
            html, new_state = client.grid_callback("c0:GB|20;12|PAGERONCLICK3|PBN;")
        except RuntimeError as exc:
            # نشست یا CallbackState از دست رفته. چون پرش با PN روی این سایت
            # قابل‌اعتماد نیست، از صفحهٔ ۱ با «بعدی» تا همان‌جا جلو می‌آییم.
            progress(f"  ! خطا ({exc}) — بازسازی نشست تا صفحهٔ {page_no}")
            client.open()
            client.search(**filters)
            reached = 1
            while reached < page_no:
                try:
                    html, new_state = client.grid_callback(
                        "c0:GB|20;12|PAGERONCLICK3|PBN;")
                except RuntimeError:
                    break
                if new_state:
                    client.hidden[STATE_KEY] = new_state
                meta2 = parse_grid(html)[1]
                if meta2 is None or meta2[0] <= reached:
                    break
                reached = meta2[0]
            # از هر صفحه‌ای که واقعاً رسیدیم ادامه بده (نه از ادعای شمارنده)
            page_no = min(page_no, reached)
            stalled = 0
            continue

        if new_state:
            client.hidden[STATE_KEY] = new_state

        batch, page_meta = parse_grid(html)
        if page_meta is None or page_meta[0] <= page_no:
            stalled += 1
            if stalled > 3:
                progress("  ! صفحه جلو نرفت — توقف")
                break
            continue

        stalled = 0
        page_no = page_meta[0]
        pages_read += 1
        take(batch)
        if page_no % 10 == 0 or page_no == hi:
            progress(f"  صفحهٔ {page_no}/{hi} — {len(collector.by_code)} دارو")

    drugs = sorted(collector.by_code.values(), key=lambda d: d["code"])
    stat = {
        "rows_seen": collector.rows_seen,
        "duplicate_rows": collector.duplicate_rows,
        "conflict_rows": collector.conflict_rows,
        "conflicts": collector.conflicts,
        "unique_codes": len(drugs),
        "reported_rows": total_rows,
        "pages_read": pages_read,
        "pages_total": page_total,
        "filtered": bool(filters),
    }
    if page_range is None and not filters and collector.rows_seen != total_rows:
        progress(f"  ⚠ {collector.rows_seen} ردیف از {total_rows} ردیف اعلام‌شده خوانده شد "
                 f"({len(drugs)} کد یکتا) — اجرا «partial» ثبت می‌شود")

    if with_specialties:
        progress(f"دریافت تخصص‌ها برای {len(drugs)} دارو (این بخش کند است)")
        for i, d in enumerate(drugs, 1):
            d["_specialties"] = client.specialties(d["code"])
            if i % 50 == 0:
                progress(f"  تخصص‌ها: {i}/{len(drugs)}")

    return drugs, codebooks, last_update, total_rows, stat


def write_error_report(path: Path, exc: BaseException, client: "TaminClient | None" = None) -> None:
    """گزارش خوانای آخرین شکست؛ در data/error.txt می‌نشیند و در CI هم upload می‌شود."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        f"زمان (UTC): {now_iso()}",
        f"مرحله: {STAGE}",
        f"نوع خطا: {type(exc).__name__}",
        f"پیام: {exc}",
    ]
    if client is not None:
        lines.append(f"درخواست آخر: {client.last_request or '-'}")
        lines.append(f"وضعیت آخر: {client.last_status or '-'}")
    lines.append("")
    lines.append("traceback:")
    lines.append("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))
    path.write_text("\n".join(lines), encoding="utf-8")


def main(argv: Iterable[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="استخراج فارماکوپهٔ تأمین اجتماعی")
    ap.add_argument("--db", default="data/tamin.db")
    ap.add_argument("--out", default="data")
    ap.add_argument("--pages", help="محدودهٔ صفحه‌ها، مثلا 1-5")
    ap.add_argument("--filter", action="append", default=[],
                    help="فیلتر به شکل NAME=VALUE روی فرم جستجو")
    ap.add_argument("--with-specialties", action="store_true",
                    help="تخصص‌های مرتبط/نامرتبط هر دارو را هم بگیر")
    ap.add_argument("--delay", type=float, default=0.35,
                    help="فاصلهٔ بین درخواست‌ها (ثانیه)")
    ap.add_argument("--keep-runs", type=int, default=24,
                    help="چند اجرا در پایگاه داده نگه داشته شود (۰ = همه)")
    args = ap.parse_args(argv)

    out_dir = Path(args.out)
    error_path = out_dir / "error.txt"
    if error_path.exists():
        error_path.unlink()  # خطای اجرای قبلی نباید برای اجرای موفق بماند

    filters: dict[str, str] = {}
    for raw in args.filter:
        if "=" in raw:
            k, v = raw.split("=", 1)
            filters[k] = v

    client = TaminClient(delay=args.delay)
    try:
        set_stage("دریافت کاتالوگ")
        drugs, codebooks, last_update, total_rows, stat = crawl(
            client, parse_pages(args.pages), filters, args.with_specialties)

        set_stage("ذخیره در پایگاه داده")
        db_path = Path(args.db)
        con = open_db(db_path)
        run_id = con.execute(
            "INSERT INTO crawl_run (started_at, source_url) VALUES (?,?)",
            (now_iso(), BASE)).lastrowid

        status = save_run(con, run_id, drugs, last_update, total_rows,
                          stats=stat,
                          sample=args.pages is not None or bool(filters))

        for name, items in codebooks.items():
            con.executemany(
                "INSERT OR REPLACE INTO codebook (run_id,list_name,value,label) "
                "VALUES (?,?,?,?)",
                [(run_id, name, i["value"], i["label"]) for i in items])
        con.commit()

        # تخصص‌ها
        if args.with_specialties:
            set_stage("ذخیرهٔ تخصص‌ها")
            for d in drugs:
                for rel, rows in d.get("_specialties", {}).items():
                    for row in rows:
                        con.execute(
                            "INSERT OR REPLACE INTO specialty (code,name,name_norm) "
                            "VALUES (?,?,?)",
                            (row["code"], row["name"], norm_name(row["name"])))
                        con.execute(
                            "INSERT OR REPLACE INTO drug_specialty "
                            "(drug_code,specialty_code,relation,status,status_date,run_id)"
                            " VALUES (?,?,?,?,?,?)",
                            (d["code"], row["code"], rel, row["status"],
                             row["status_date"], run_id))
            con.commit()

        set_stage("نوشتن خروجی‌ها")
        changes = export(con, out_dir, current_run=run_id)
        quality_path = write_quality_report(out_dir, run_id, stat)

        if args.keep_runs > 0:
            old = [r["run_id"] for r in con.execute(
                "SELECT run_id FROM crawl_run ORDER BY run_id DESC LIMIT -1 OFFSET ?",
                (args.keep_runs,))]
            for rid in old:
                con.execute("DELETE FROM drug_snapshot WHERE run_id=?", (rid,))
                con.execute("DELETE FROM codebook WHERE run_id=?", (rid,))
                con.execute("DELETE FROM crawl_run WHERE run_id=?", (rid,))
            if old:
                con.commit()
                print(f"{len(old)} اجرای قدیمی از پایگاه داده پاک شد.")

        (out_dir / "codebook.json").write_text(
            json.dumps(codebooks, ensure_ascii=False, indent=2), encoding="utf-8")
        con.close()
    except Exception as exc:  # noqa: BLE001 — گزارش خوانا برای CI و کاربر
        write_error_report(error_path, exc, client)
        print(f"خطا در مرحلهٔ «{STAGE}»: {type(exc).__name__}: {exc}", file=sys.stderr)
        print(f"گزارش خطا: {error_path}", file=sys.stderr)
        return 1

    print(f"\n{len(drugs)} دارو در {db_path} ذخیره شد (اجرای #{run_id}، وضعیت: {status}).")
    print(f"کیفیت داده: {quality_path}")
    if status != "ok":
        print("⚠ استخراج کامل نبود؛ این اجرا در محاسبهٔ دلتا نادیده گرفته می‌شود.")
    if changes is not None:
        print(f"{len(changes)} تغییر نسبت به اجرای قبلی -> {args.out}/delta.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
