"""دسترسی خواندنی به پایگاه دادهٔ SQLite فارماکوپه."""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = ROOT / "schema.sql"


def db_path() -> Path:
    return Path(os.environ.get("TAMIN_DB", str(ROOT / "data" / "tamin.db")))


def ensure_db() -> Path:
    """اگر فایل پایگاه داده نباشد، با ساختار schema.sql ساخته می‌شود."""
    path = db_path()
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(path)
        try:
            con.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
            con.commit()
        finally:
            con.close()
    return path


def connect() -> sqlite3.Connection:
    con = sqlite3.connect(ensure_db())
    con.row_factory = sqlite3.Row
    return con
