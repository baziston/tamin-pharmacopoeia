"""پشتیبان‌گیری امن از پایگاه دادهٔ SQLite یا PostgreSQL.

اجرا:
    python -m db.backup --output-dir data/backups --keep 14
    python -m db.backup --source data/tamin.db
    python -m db.backup --database-url postgresql+psycopg://user@host/db

برای SQLite از sqlite3.Connection.backup استفاده می‌شود (کپی سازگار حتی با WAL)
و فایل مقصد پیش از جابه‌جایی نهایی بررسی و fsync می‌شود. برای PostgreSQL دستور
pg_dump با فرمت custom اجرا می‌شود و مشخصات اتصال از URL/محیط خوانده می‌شود؛ رمز
عبور در آرگومان‌ها، نام فایل یا پیام‌های خطا نوشته نمی‌شود.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from .models import Base

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT_DIR = ROOT / "data" / "backups"
DEFAULT_KEEP = 14

BACKUP_NAME_RE = re.compile(r"^backup-(\d{8}-\d{6})(?:-\d+)?\.(db|dump)$")
_REQUIRED_TABLES = set(Base.metadata.tables.keys())


class BackupError(RuntimeError):
    pass


@dataclass(frozen=True)
class BackupResult:
    path: Path
    checksum_path: Path
    checksum: str
    kind: str
    tables: dict[str, int]


@dataclass(frozen=True)
class RestoreResult:
    target: str
    kind: str
    tables: dict[str, int]
    checksum_verified: bool


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def checksum_path_for(path: Path) -> Path:
    return Path(str(path) + ".sha256")


def write_checksum_sidecar(path: Path, checksum: str) -> Path:
    sidecar = checksum_path_for(path)
    with sidecar.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(f"{checksum}  {Path(path).name}\n")
        handle.flush()
        os.fsync(handle.fileno())
    return sidecar


def verify_checksum(path: Path, expected: str | None = None) -> str:
    path = Path(path)
    if not path.exists():
        raise BackupError("فایل پشتیبان پیدا نشد.")
    sidecar = checksum_path_for(path)
    if expected is None:
        if not sidecar.exists():
            raise BackupError(
                "فایل checksum (پسوند .sha256) پیدا نشد؛ برای تأیید دستی از --checksum استفاده کنید."
            )
        try:
            expected = sidecar.read_text(encoding="utf-8").strip().split()[0]
        except (OSError, IndexError):
            raise BackupError("فایل checksum قابل خواندن نیست.") from None
    expected = expected.strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise BackupError("مقدار checksum معتبر نیست (باید ۶۴ رقم هگز باشد).")
    actual = sha256_file(path)
    if not hmac.compare_digest(actual, expected):
        raise BackupError("checksum فایل پشتیبان مطابقت ندارد؛ فایل ممکن است خراب شده باشد.")
    return actual


def _fsync_file(path: Path) -> None:
    fd = os.open(str(path), os.O_RDWR)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def timestamp_name(output_dir: Path, extension: str) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    candidate = output_dir / f"backup-{stamp}.{extension}"
    index = 1
    while candidate.exists() or checksum_path_for(candidate).exists():
        candidate = output_dir / f"backup-{stamp}-{index}.{extension}"
        index += 1
    return candidate


def prune_backups(output_dir: Path, keep: int | None) -> list[Path]:
    if keep is None or keep <= 0:
        return []
    if not output_dir.exists():
        return []
    entries: list[tuple[str, Path]] = []
    for path in output_dir.iterdir():
        if not path.is_file():
            continue
        match = BACKUP_NAME_RE.match(path.name)
        if match:
            entries.append((match.group(1), path))
    entries.sort(key=lambda item: (item[0], item[1].name), reverse=True)
    deleted: list[Path] = []
    for _stamp, path in entries[keep:]:
        sidecar = checksum_path_for(path)
        try:
            path.unlink()
            deleted.append(path)
        except OSError:
            pass
        if sidecar.exists():
            try:
                sidecar.unlink()
                deleted.append(sidecar)
            except OSError:
                pass
    return deleted


def _scrub_secrets(message: str, parsed_url: Any) -> str:
    text_value = message or ""
    password = getattr(parsed_url, "password", None)
    if password:
        text_value = text_value.replace(str(password), "***")
    return text_value


def _sqlite_path_from_url(url: str) -> Path:
    try:
        parsed = make_url(url)
    except Exception:
        raise BackupError("آدرس پایگاه دادهٔ SQLite معتبر نیست.") from None
    if not parsed.database:
        raise BackupError("مسیر پایگاه دادهٔ SQLite در آدرس مشخص نیست.")
    return Path(parsed.database)


def _sqlite_path_default() -> Path:
    return Path(os.environ.get("TAMIN_DB", str(ROOT / "data" / "tamin.db")))


def _quote_identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def read_sqlite_tables(path: Path, *, require_expected: bool = False) -> dict[str, int]:
    path = Path(path)
    if not path.exists():
        raise BackupError("فایل پایگاه دادهٔ SQLite پیدا نشد.")
    connection = sqlite3.connect(str(path))
    try:
        check = connection.execute("PRAGMA integrity_check").fetchone()
        if not check or check[0] != "ok":
            raise BackupError("بررسی سلامت پایگاه دادهٔ SQLite ناموفق بود.")
        names = [
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
                " AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        if require_expected:
            missing = sorted(_REQUIRED_TABLES - set(names))
            if missing:
                raise BackupError(
                    "برخی جدول‌های مورد انتظار در پایگاه داده وجود ندارند: "
                    + ", ".join(missing)
                )
        counts: dict[str, int] = {}
        for name in names:
            counts[name] = int(connection.execute(
                f"SELECT COUNT(*) FROM {_quote_identifier(name)}"
            ).fetchone()[0])
        return counts
    except sqlite3.DatabaseError as exc:
        raise BackupError(f"خطا در خواندن پایگاه دادهٔ SQLite: {exc}") from None
    finally:
        connection.close()


def read_sqlalchemy_tables(database_url: str, *,
                           require_expected: bool = False) -> dict[str, int]:
    try:
        engine = create_engine(database_url, pool_pre_ping=True)
    except Exception:
        raise BackupError("آدرس پایگاه دادهٔ PostgreSQL معتبر نیست.") from None
    try:
        with engine.connect() as connection:
            names = sorted(inspect(connection).get_table_names())
            if require_expected:
                missing = sorted(_REQUIRED_TABLES - set(names))
                if missing:
                    raise BackupError(
                        "برخی جدول‌های مورد انتظار در پایگاه داده وجود ندارند: "
                        + ", ".join(missing)
                    )
            counts: dict[str, int] = {}
            for name in names:
                counts[name] = int(
                    connection.execute(
                        text(f"SELECT COUNT(*) FROM {_quote_identifier(name)}")
                    ).scalar_one()
                )
            return counts
    except BackupError:
        raise
    except SQLAlchemyError as exc:
        message = str(exc)
        try:
            parsed = make_url(database_url)
            if parsed.password:
                message = message.replace(str(parsed.password), "***")
        except Exception:
            pass
        raise BackupError(
            f"بررسی پایگاه دادهٔ PostgreSQL ناموفق بود: {message}"
        ) from None
    finally:
        engine.dispose()


def backup_sqlite(source_path: Path, output_dir: Path,
                  keep: int | None = DEFAULT_KEEP) -> BackupResult:
    source_path = Path(source_path).resolve()
    if not source_path.exists():
        raise BackupError("فایل پایگاه دادهٔ SQLite برای پشتیبان‌گیری پیدا نشد.")
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    final_path = timestamp_name(output_dir, "db")
    temp_path = final_path.with_name(final_path.name + ".part")
    source_conn = None
    dest_conn = None
    try:
        source_conn = sqlite3.connect(str(source_path), timeout=30)
        dest_conn = sqlite3.connect(str(temp_path))
        source_conn.backup(dest_conn)
        dest_conn.commit()
    except sqlite3.DatabaseError as exc:
        raise BackupError(f"پشتیبان‌گیری SQLite ناموفق بود: {exc}") from None
    finally:
        if dest_conn is not None:
            dest_conn.close()
        if source_conn is not None:
            source_conn.close()

    try:
        tables = read_sqlite_tables(temp_path, require_expected=False)
        _fsync_file(temp_path)
        os.replace(temp_path, final_path)
    except Exception:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    checksum = sha256_file(final_path)
    sidecar = write_checksum_sidecar(final_path, checksum)
    prune_backups(output_dir, keep)
    return BackupResult(final_path, sidecar, checksum, "sqlite", tables)


def _pg_env_from_url(database_url: str) -> tuple[dict[str, str], Any]:
    try:
        parsed = make_url(database_url)
    except Exception:
        raise BackupError("آدرس پایگاه دادهٔ PostgreSQL معتبر نیست.") from None
    if not str(parsed.drivername).startswith("postgres"):
        raise BackupError("آدرس پایگاه داده باید مربوط به PostgreSQL باشد.")
    env = os.environ.copy()
    if parsed.host:
        env["PGHOST"] = parsed.host
    if parsed.port:
        env["PGPORT"] = str(parsed.port)
    if parsed.username:
        env["PGUSER"] = parsed.username
    if parsed.password is not None:
        env["PGPASSWORD"] = str(parsed.password)
    if parsed.database:
        env["PGDATABASE"] = parsed.database
    return env, parsed


def backup_postgres(database_url: str, output_dir: Path,
                    keep: int | None = DEFAULT_KEEP,
                    runner: Callable[..., Any] | None = None) -> BackupResult:
    pg_dump = shutil.which("pg_dump")
    if pg_dump is None:
        raise BackupError(
            "دستور pg_dump پیدا نشد؛ PostgreSQL Client را نصب کنید یا از دستور "
            "مستند Docker در README استفاده کنید."
        )
    env, parsed = _pg_env_from_url(database_url)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    final_path = timestamp_name(output_dir, "dump")
    temp_path = final_path.with_name(final_path.name + ".part")
    command = [
        pg_dump,
        "--format=custom",
        "--no-owner",
        "--no-privileges",
        "--no-password",
        "--file",
        str(temp_path),
    ]
    run = runner or subprocess.run
    try:
        result = run(command, env=env, capture_output=True, text=True)
    except OSError as exc:
        raise BackupError(f"اجرای pg_dump ناموفق بود: {exc}") from None
    if getattr(result, "returncode", 1) != 0:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        detail = _scrub_secrets(
            (getattr(result, "stderr", "") or getattr(result, "stdout", "") or "").strip(),
            parsed,
        )[:1000]
        raise BackupError(f"pg_dump ناموفق بود: {detail or 'خطای نامشخص'}")
    if not temp_path.exists() or temp_path.stat().st_size == 0:
        raise BackupError("فایل پشتیبان PostgreSQL ساخته نشد یا خالی است.")
    _fsync_file(temp_path)
    os.replace(temp_path, final_path)
    checksum = sha256_file(final_path)
    sidecar = write_checksum_sidecar(final_path, checksum)
    prune_backups(output_dir, keep)
    return BackupResult(final_path, sidecar, checksum, "postgresql", {})


def backup_database(database_url: str | None = None,
                    source_path: str | Path | None = None,
                    output_dir: str | Path | None = None,
                    keep: int | None = DEFAULT_KEEP,
                    runner: Callable[..., Any] | None = None) -> BackupResult:
    out = Path(output_dir) if output_dir else DEFAULT_OUTPUT_DIR
    if source_path is not None:
        return backup_sqlite(Path(source_path), out, keep)
    url = database_url or os.environ.get("DATABASE_URL")
    if not url:
        return backup_sqlite(_sqlite_path_default(), out, keep)
    if url.lower().startswith("sqlite"):
        return backup_sqlite(_sqlite_path_from_url(url), out, keep)
    if url.lower().startswith("postgres"):
        return backup_postgres(url, out, keep, runner=runner)
    raise BackupError("نوع پایگاه داده پشتیبانی نمی‌شود (فقط SQLite و PostgreSQL).")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="پشتیبان‌گیری زمان‌دار از پایگاه دادهٔ SQLite یا PostgreSQL با checksum"
    )
    parser.add_argument("--source", help="مسیر فایل SQLite (در نبود آن از DATABASE_URL/TAMIN_DB استفاده می‌شود)")
    parser.add_argument("--database-url", help="آدرس SQLAlchemy پایگاه داده (SQLite یا PostgreSQL)")
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR),
                        help="پوشهٔ ذخیرهٔ پشتیبان‌ها (پیش‌فرض data/backups)")
    parser.add_argument("--keep", type=int, default=DEFAULT_KEEP,
                        help="تعداد آخرین پشتیبان‌های نگهداری‌شده (۰ = بدون حذف؛ پیش‌فرض ۱۴)")
    args = parser.parse_args(argv)
    try:
        result = backup_database(
            database_url=args.database_url,
            source_path=args.source,
            output_dir=args.output_dir,
            keep=args.keep,
        )
    except BackupError as exc:
        print(f"خطا: {exc}", file=sys.stderr)
        return 1
    print(f"پشتیبان ساخته شد: {result.path}")
    print(f"نوع: {result.kind}")
    print(f"checksum (SHA-256): {result.checksum}")
    print(f"فایل checksum: {result.checksum_path}")
    if result.tables:
        print("شمارش ردیف‌ها:")
        for table, count in sorted(result.tables.items()):
            print(f"  {table}: {count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
