"""بازیابی پایگاه داده از فایل پشتیبان با بررسی checksum، سلامت جدول‌ها و شمارش ردیف‌ها.

اجرا:
    python -m db.restore data/backups/backup-YYYYMMDD-HHMMSS.db --target data/tamin.db
    python -m db.restore data/backups/backup-YYYYMMDD-HHMMSS.dump \
        --database-url postgresql+psycopg://user@host/db
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

from .backup import (
    BackupError,
    RestoreResult,
    _fsync_file,
    _pg_env_from_url,
    _scrub_secrets,
    _sqlite_path_default,
    _sqlite_path_from_url,
    read_sqlalchemy_tables,
    read_sqlite_tables,
    verify_checksum,
)


def restore_sqlite(backup_path: str | Path, target_path: str | Path,
                   checksum: str | None = None) -> RestoreResult:
    backup = Path(backup_path).resolve()
    target = Path(target_path).resolve()
    if backup == target:
        raise BackupError("فایل پشتیبان و پایگاه دادهٔ مقصد یکی هستند.")
    verify_checksum(backup, checksum)
    backup_tables = read_sqlite_tables(backup, require_expected=True)

    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".restore.part")
    try:
        shutil.copyfile(backup, temp)
        _fsync_file(temp)
        os.replace(temp, target)
    except OSError as exc:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise BackupError(f"جایگزینی فایل پایگاه داده ناموفق بود: {exc}") from None

    # فایل‌های WAL/SHM قدیمی نباید روی پایگاه تازه‌بازیابی‌شده باقی بمانند.
    for suffix in ("-wal", "-shm"):
        stale = target.with_name(target.name + suffix)
        if stale.exists():
            try:
                stale.unlink()
            except OSError:
                pass

    restored_tables = read_sqlite_tables(target, require_expected=True)
    if restored_tables != backup_tables:
        raise BackupError(
            "شمارش ردیف‌ها پس از بازیابی با نسخهٔ پشتیبان یکسان نیست."
        )
    return RestoreResult(
        target=str(target),
        kind="sqlite",
        tables=restored_tables,
        checksum_verified=True,
    )


def _only_pg_version_skew(stderr: str) -> bool:
    """تحمل خطای شناخته‌شدهٔ SET transaction_timeout بین pg_dump جدید و سرور قدیمی‌تر."""
    lines = [line.strip() for line in (stderr or "").splitlines() if line.strip()]
    if not lines:
        return False
    for line in lines:
        if 'unrecognized configuration parameter "transaction_timeout"' in line:
            continue
        if line == "Command was: SET transaction_timeout = 0;":
            continue
        if re.fullmatch(r"pg_restore: warning: errors ignored on restore: \d+", line):
            continue
        return False
    return True


def restore_postgres(backup_path: str | Path, database_url: str,
                     checksum: str | None = None,
                     runner: Callable[..., Any] | None = None) -> RestoreResult:
    backup = Path(backup_path).resolve()
    verify_checksum(backup, checksum)
    pg_restore = shutil.which("pg_restore")
    if pg_restore is None:
        raise BackupError(
            "دستور pg_restore پیدا نشد؛ PostgreSQL Client را نصب کنید یا از دستور "
            "مستند Docker در README استفاده کنید."
        )
    env, parsed = _pg_env_from_url(database_url)
    target_database = parsed.database
    if not target_database:
        raise BackupError("نام پایگاه دادهٔ مقصد در آدرس مشخص نیست.")
    command = [
        pg_restore,
        "--clean",
        "--if-exists",
        "--no-owner",
        "--no-privileges",
        "--no-password",
        "--dbname",
        target_database,
        str(backup),
    ]
    run = runner or subprocess.run
    try:
        result = run(command, env=env, capture_output=True, text=True)
    except OSError as exc:
        raise BackupError(f"اجرای pg_restore ناموفق بود: {exc}") from None
    if getattr(result, "returncode", 1) != 0:
        raw_stderr = getattr(result, "stderr", "") or ""
        detail = _scrub_secrets(
            (raw_stderr or getattr(result, "stdout", "") or "").strip(),
            parsed,
        )[:1000]
        if not _only_pg_version_skew(raw_stderr):
            raise BackupError(f"pg_restore ناموفق بود: {detail or 'خطای نامشخص'}")

    tables = read_sqlalchemy_tables(database_url, require_expected=True)
    clean_target = parsed.render_as_string(hide_password=True)
    return RestoreResult(
        target=clean_target,
        kind="postgresql",
        tables=tables,
        checksum_verified=True,
    )


def restore_database(backup_path: str | Path,
                     target_path: str | Path | None = None,
                     database_url: str | None = None,
                     checksum: str | None = None) -> RestoreResult:
    backup = Path(backup_path)
    suffix = backup.suffix.lower()
    if suffix == ".db":
        if target_path is not None:
            text_target = str(target_path)
            if text_target.lower().startswith("sqlite"):
                source = _sqlite_path_from_url(text_target)
            else:
                source = Path(text_target)
        elif database_url and database_url.lower().startswith("sqlite"):
            source = _sqlite_path_from_url(database_url)
        elif database_url and database_url.lower().startswith("postgres"):
            raise BackupError(
                "فایل پشتیبان SQLite است اما آدرس مقصد PostgreSQL داده شده است."
            )
        else:
            source = _sqlite_path_default()
        return restore_sqlite(backup, source, checksum=checksum)

    if suffix == ".dump":
        url = database_url or os.environ.get("DATABASE_URL")
        if not url:
            raise BackupError(
                "برای بازیابی پشتیبان PostgreSQL، --database-url یا متغیر DATABASE_URL را تنظیم کنید."
            )
        if not url.lower().startswith("postgres"):
            raise BackupError("آدرس مقصد باید مربوط به PostgreSQL باشد.")
        return restore_postgres(backup, url, checksum=checksum)

    raise BackupError("پسوند فایل پشتیبان باید .db (SQLite) یا .dump (PostgreSQL) باشد.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="بازیابی پایگاه داده از پشتیبان با بررسی checksum و شمارش ردیف‌ها"
    )
    parser.add_argument("backup", help="مسیر فایل پشتیبان (.db یا .dump)")
    parser.add_argument("--target", help="مسیر فایل مقصد SQLite (یا DATABASE_URL از نوع sqlite)")
    parser.add_argument("--database-url", help="آدرس SQLAlchemy مقصد PostgreSQL")
    parser.add_argument("--checksum", help="checksum SHA-256 مورد انتظار (در نبود آن از فایل .sha256 خوانده می‌شود)")
    args = parser.parse_args(argv)
    try:
        result = restore_database(
            args.backup,
            target_path=args.target,
            database_url=args.database_url,
            checksum=args.checksum,
        )
    except BackupError as exc:
        print(f"خطا: {exc}", file=sys.stderr)
        return 1
    print(f"بازیابی انجام شد: {result.target}")
    print(f"نوع: {result.kind}")
    print(f"checksum تأیید شد: {'بله' if result.checksum_verified else 'خیر'}")
    print("شمارش ردیف‌های پایگاه دادهٔ بازیابی‌شده:")
    for table, count in sorted(result.tables.items()):
        print(f"  {table}: {count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
