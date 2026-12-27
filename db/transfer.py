"""انتقال داده از SQLite فارماکوپه به PostgreSQL و بررسی یکی‌بودن داده‌ها.

اجرا:
    python -m db.transfer --source data/tamin.db \
        --database-url postgresql+psycopg://tamin:tamin@localhost:5432/tamin

پیش‌فرض: قبل از انتقال، مهاجرت‌های Alembic تا head اجرا می‌شوند
(با --no-migrate غیرفعال می‌شود)، جدول‌های مقصد پاک و از نو پر می‌شوند
(با --no-clean غیرفعال)، و در پایان ردیف‌های مبدأ و مقصد مقایسه می‌شوند.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from sqlalchemy import create_engine, inspect, text

from .models import Base

ROOT = Path(__file__).resolve().parent.parent

# ترتیب درج (والد پیش از فرزند) و ترتیب پاک‌کردن برعکس آن.
TABLES = [
    "crawl_run",
    "drug",
    "specialty",
    "drug_snapshot",
    "drug_specialty",
    "codebook",
]


class TransferError(RuntimeError):
    pass


def sqlite_url(path: str | Path) -> str:
    return f"sqlite:///{Path(path).resolve().as_posix()}"


def run_migrations(target_url: str) -> None:
    """اجرای alembic upgrade head روی پایگاه دادهٔ مقصد."""
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", target_url)
    cfg.attributes["url"] = target_url
    command.upgrade(cfg, "head")


def _sort_key(row: tuple) -> tuple:
    """کلید مرتب‌سازی مقاوم در برابر None (مقایسهٔ مخلوط None و رشته خطا ندهد)."""
    return tuple(
        (0, 0) if v is None else (1, v) if isinstance(v, (int, float)) else (2, str(v))
        for v in row
    )


def _read_all(conn, table) -> list[tuple]:
    cols = ", ".join(f'"{c.name}"' for c in table.columns)
    rows = [tuple(r) for r in conn.execute(text(f"SELECT {cols} FROM {table.name}")).all()]
    return sorted(rows, key=_sort_key)


def verify(source_url: str, target_url: str) -> dict[str, int]:
    """مقایسهٔ کامل ردیف‌به‌ردیف هر جدول بین مبدأ و مقصد."""
    src = create_engine(source_url)
    tgt = create_engine(target_url)
    counts: dict[str, int] = {}
    try:
        with src.connect() as s, tgt.connect() as t:
            for name in TABLES:
                table = Base.metadata.tables[name]
                srows = _read_all(s, table)
                trows = _read_all(t, table)
                if len(srows) != len(trows):
                    raise TransferError(
                        f"تعداد ردیف‌های جدول {name} برابر نیست: "
                        f"مبدأ {len(srows)}، مقصد {len(trows)}"
                    )
                if srows != trows:
                    for i, (a, b) in enumerate(zip(srows, trows)):
                        if a != b:
                            raise TransferError(
                                f"داده‌های جدول {name} یکی نیست: ردیف {i + 1}\n"
                                f"مبدأ: {a}\nمقصد: {b}"
                            )
                counts[name] = len(trows)
    finally:
        src.dispose()
        tgt.dispose()
    return counts


def transfer(source_url: str, target_url: str, clean: bool = True,
             verify_after: bool = True) -> dict[str, int]:
    if source_url == target_url:
        raise TransferError("مبدأ و مقصد یکی هستند؛ انتقال انجام نشد")

    src = create_engine(source_url)
    tgt = create_engine(target_url)
    try:
        with src.connect() as s, tgt.begin() as t:
            # وجود جدول‌های مبدأ را بسنج
            existing = set(inspect(s).get_table_names())
            missing = [n for n in TABLES if n not in existing]
            if missing:
                raise TransferError(
                    "جدول‌های مبدأ پیدا نشد: " + ", ".join(missing)
                )

            if clean:
                for name in reversed(TABLES):
                    t.execute(Base.metadata.tables[name].delete())

            for name in TABLES:
                table = Base.metadata.tables[name]
                cols = ", ".join(f'"{c.name}"' for c in table.columns)
                rows = s.execute(text(f"SELECT {cols} FROM {name}")).mappings().all()
                if rows:
                    t.execute(table.insert(), [dict(r) for r in rows])

            # دنبالهٔ run_id در PostgreSQL بعد از درج با شناسه‌های صریح جلو برود
            if tgt.dialect.name == "postgresql":
                t.execute(text(
                    "SELECT setval(pg_get_serial_sequence('crawl_run', 'run_id'),"
                    " COALESCE((SELECT MAX(run_id) FROM crawl_run), 1), true)"
                ))
    finally:
        src.dispose()
        tgt.dispose()

    if verify_after:
        return verify(source_url, target_url)
    return {}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="انتقال دادهٔ فارماکوپه از SQLite به PostgreSQL")
    ap.add_argument("--source", default=os.environ.get("TAMIN_DB", "data/tamin.db"),
                    help="مسیر فایل SQLite مبدأ (پیش‌فرض: data/tamin.db)")
    ap.add_argument("--database-url", default=os.environ.get("DATABASE_URL"),
                    help="آدرس SQLAlchemy مقصد (پیش‌فرض: متغیر محیطی DATABASE_URL)")
    ap.add_argument("--no-clean", action="store_true",
                    help="جدول‌های مقصد پاک نشوند")
    ap.add_argument("--no-migrate", action="store_true",
                    help="مهاجرت Alembic اجرا نشود")
    ap.add_argument("--no-verify", action="store_true",
                    help="مقایسهٔ ردیف‌به‌ردیف انجام نشود")
    args = ap.parse_args(argv)

    if not args.database_url:
        print("خطا: مقصد تعیین نشده است. --database-url یا متغیر محیطی "
              "DATABASE_URL لازم است.", file=sys.stderr)
        return 2

    source_url = args.source if "://" in args.source else sqlite_url(args.source)
    target_url = args.database_url

    try:
        if not args.no_migrate:
            run_migrations(target_url)
        counts = transfer(source_url, target_url,
                          clean=not args.no_clean,
                          verify_after=not args.no_verify)
    except TransferError as exc:
        print(f"خطا: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 — خطای اتصال/مهاجرت هم خوانا گزارش شود
        print(f"خطا در انتقال یا مهاجرت: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    print("انتقال انجام شد:")
    for name in TABLES:
        if counts:
            print(f"  {name}: {counts[name]} ردیف")
    if counts:
        print("بررسی کرد: همهٔ ردیف‌های جدول‌ها با مبدأ یکسان است.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
