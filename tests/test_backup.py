"""تست‌های پشتیبان‌گیری و بازیابی پایگاه داده (SQLite واقعی + مسیر PostgreSQL)."""
from __future__ import annotations

import re
import shutil
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from db import backup as backup_mod  # noqa: E402
from db.backup import (  # noqa: E402
    BackupError,
    backup_database,
    backup_postgres,
    read_sqlite_tables,
    verify_checksum,
)
from db.models import Base, Drug  # noqa: E402
from db.restore import restore_database, restore_postgres  # noqa: E402


def _make_db(path: Path, codes=("01279", "01280")) -> None:
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        for code in codes:
            session.add(Drug(code=code, name=f"DRUG {code}", insured="است"))
        session.commit()
    engine.dispose()


def _codes(path: Path) -> list[str]:
    con = sqlite3.connect(path)
    rows = [row[0] for row in con.execute(
        "SELECT code FROM drug ORDER BY code").fetchall()]
    con.close()
    return rows


def test_sqlite_backup_creates_timestamped_file_checksum_and_counts(tmp_path):
    db = tmp_path / "tamin.db"
    _make_db(db)
    result = backup_database(source_path=db, output_dir=tmp_path / "backups",
                             keep=5)
    assert result.kind == "sqlite"
    assert re.fullmatch(r"backup-\d{8}-\d{6}(?:-\d+)?\.db", result.path.name)
    assert result.path.exists()
    assert result.checksum_path.exists()
    assert result.checksum_path.name.endswith(".sha256")
    assert result.checksum == backup_mod.sha256_file(result.path)
    sidecar_text = result.checksum_path.read_text(encoding="utf-8")
    assert result.checksum in sidecar_text and result.path.name in sidecar_text
    assert result.tables["drug"] == 2
    assert read_sqlite_tables(result.path)["drug"] == 2
    assert verify_checksum(result.path) == result.checksum


def test_retention_keeps_newest_and_removes_old_backups_and_sidecars(tmp_path):
    db = tmp_path / "tamin.db"
    _make_db(db)
    out = tmp_path / "backups"
    first = backup_database(source_path=db, output_dir=out, keep=2)

    old1 = out / "backup-20200101-000000.db"
    old1.write_bytes(b"old-1")
    old1_sidecar = backup_mod.write_checksum_sidecar(
        old1, backup_mod.sha256_file(old1))
    old2 = out / "backup-20200102-000000.db"
    old2.write_bytes(b"old-2")
    old2_sidecar = backup_mod.write_checksum_sidecar(
        old2, backup_mod.sha256_file(old2))
    unrelated = out / "notes.db"
    unrelated.write_bytes(b"not a backup")

    second = backup_database(source_path=db, output_dir=out, keep=2)
    matching = sorted(p for p in out.iterdir()
                      if re.fullmatch(r"backup-\d{8}-\d{6}(?:-\d+)?\.db", p.name))
    assert len(matching) == 2
    assert second.path in matching
    assert first.path in matching
    assert not old1.exists() and not old1_sidecar.exists()
    assert not old2.exists() and not old2_sidecar.exists()
    assert unrelated.exists()


def test_sqlite_restore_roundtrip_verifies_tables_and_counts(tmp_path):
    db = tmp_path / "tamin.db"
    _make_db(db, codes=("01279", "01280"))
    result = backup_database(source_path=db, output_dir=tmp_path / "backups",
                             keep=5)

    con = sqlite3.connect(db)
    con.execute("DELETE FROM drug")
    con.execute("INSERT INTO drug (code, name) VALUES ('99999', 'CHANGED')")
    con.commit()
    con.close()
    assert _codes(db) == ["99999"]

    restored = restore_database(result.path, target_path=db)
    assert restored.kind == "sqlite"
    assert restored.checksum_verified is True
    assert restored.tables["drug"] == 2
    assert _codes(db) == ["01279", "01280"]
    assert not list(tmp_path.glob("*.restore.part"))
    # فایل پشتیبان دست‌نخورده است
    assert verify_checksum(result.path) == result.checksum


def test_restore_rejects_bad_checksum_missing_sidecar_and_corrupt_backup(tmp_path):
    db = tmp_path / "tamin.db"
    _make_db(db)
    result = backup_database(source_path=db, output_dir=tmp_path / "backups",
                             keep=5)

    con = sqlite3.connect(db)
    con.execute("UPDATE drug SET name = 'AFTER'")
    con.commit()
    con.close()

    original_sidecar = result.checksum_path.read_text(encoding="utf-8")
    result.checksum_path.write_text("0" * 64 + "  " + result.path.name + "\n",
                                    encoding="utf-8")
    with pytest.raises(BackupError):
        restore_database(result.path, target_path=db)
    con = sqlite3.connect(db)
    assert con.execute("SELECT name FROM drug WHERE code='01279'").fetchone()[0] == "AFTER"
    con.close()

    result.checksum_path.unlink()
    with pytest.raises(BackupError):
        restore_database(result.path, target_path=db)
    # با checksum دستی، بازیابی حتی بدون فایل جانبی انجام می‌شود
    restored = restore_database(result.path, target_path=db,
                                checksum=result.checksum)
    assert restored.checksum_verified is True
    assert _codes(db) == ["01279", "01280"]

    corrupt = tmp_path / "backups" / "backup-20200101-000000.db"
    corrupt.write_bytes(b"not a sqlite database")
    corrupt_checksum = backup_mod.sha256_file(corrupt)
    with pytest.raises(BackupError):
        restore_database(corrupt, target_path=db, checksum=corrupt_checksum)


def test_postgres_backup_command_uses_env_and_no_password_in_args_or_name(
        tmp_path, monkeypatch):
    monkeypatch.setattr(backup_mod.shutil, "which",
                        lambda name: "/usr/bin/pg_dump" if name == "pg_dump" else None)
    calls = {}

    def fake_run(command, env=None, capture_output=False, text=False):
        calls["command"] = command
        calls["env"] = env
        output_index = command.index("--file") + 1
        Path(command[output_index]).write_bytes(b"PGDMP-test")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    url = "postgresql+psycopg://tamin:SuperSecret@dbhost:5432/tamin_db"
    result = backup_postgres(url, tmp_path / "backups", keep=5,
                             runner=fake_run)
    assert result.kind == "postgresql"
    assert re.fullmatch(r"backup-\d{8}-\d{6}(?:-\d+)?\.dump", result.path.name)
    assert "SuperSecret" not in result.path.name
    assert "SuperSecret" not in " ".join(calls["command"])
    assert calls["env"]["PGHOST"] == "dbhost"
    assert calls["env"]["PGPORT"] == "5432"
    assert calls["env"]["PGUSER"] == "tamin"
    assert calls["env"]["PGDATABASE"] == "tamin_db"
    assert calls["env"]["PGPASSWORD"] == "SuperSecret"
    assert "--format=custom" in calls["command"]
    assert "--no-password" in calls["command"]
    assert result.checksum == backup_mod.sha256_file(result.path)
    assert verify_checksum(result.path) == result.checksum


def test_postgres_restore_command_uses_env_and_verifies_tables(
        tmp_path, monkeypatch):
    backup_file = tmp_path / "backups" / "backup-20260101-000000.dump"
    backup_file.parent.mkdir()
    backup_file.write_bytes(b"PGDMP-test")
    checksum = backup_mod.sha256_file(backup_file)
    backup_mod.write_checksum_sidecar(backup_file, checksum)

    monkeypatch.setattr(
        "db.restore.shutil.which",
        lambda name: "/usr/bin/pg_restore" if name == "pg_restore" else None,
    )

    calls = {}

    def fake_run(command, env=None, capture_output=False, text=False):
        calls["command"] = command
        calls["env"] = env
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(
        "db.restore.read_sqlalchemy_tables",
        lambda url, require_expected=False: {"drug": 2, "prescription": 0},
    )
    url = "postgresql+psycopg://tamin:SuperSecret@dbhost:5432/tamin_db"
    result = restore_postgres(backup_file, url, runner=fake_run)
    assert result.kind == "postgresql"
    assert result.checksum_verified is True
    assert result.tables == {"drug": 2, "prescription": 0}
    assert "SuperSecret" not in result.target
    assert "SuperSecret" not in " ".join(calls["command"])
    assert "--clean" in calls["command"]
    assert "--if-exists" in calls["command"]
    assert "--no-password" in calls["command"]
    assert calls["env"]["PGDATABASE"] == "tamin_db"
    assert calls["env"]["PGPASSWORD"] == "SuperSecret"
    assert str(backup_file) in calls["command"]


def test_backup_and_restore_cli_smoke(tmp_path, capsys):
    db = tmp_path / "tamin.db"
    _make_db(db)
    out = tmp_path / "backups"
    assert backup_mod.main(["--source", str(db), "--output-dir", str(out),
                            "--keep", "3"]) == 0
    output = capsys.readouterr().out
    assert "پشتیبان ساخته شد" in output
    assert "checksum (SHA-256)" in output
    backups = list(out.glob("backup-*.db"))
    assert len(backups) == 1

    from db.restore import main as restore_main
    assert restore_main([str(backups[0]), "--target", str(db)]) == 0
    output = capsys.readouterr().out
    assert "بازیابی انجام شد" in output
    assert "drug: 2" in output


def _postgres_tools_available() -> bool:
    import os
    return bool(shutil.which("pg_dump") and shutil.which("pg_restore")
                and os.environ.get("TEST_DATABASE_URL"))


@pytest.mark.skipif(not _postgres_tools_available(),
                    reason="pg_dump/pg_restore or TEST_DATABASE_URL not available")
def test_postgres_backup_restore_roundtrip_on_test_database(tmp_path):
    import os
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url
    from sqlalchemy.orm import Session

    base = make_url(os.environ["TEST_DATABASE_URL"])
    db_name = "tamin_backup_test"
    admin_engine = create_engine(base.set(database="postgres"),
                                  isolation_level="AUTOCOMMIT")
    try:
        with admin_engine.connect() as conn:
            conn.execute(text(f"DROP DATABASE IF EXISTS {db_name} WITH (FORCE)"))
            conn.execute(text(f"CREATE DATABASE {db_name}"))
        target_url = base.set(database=db_name).render_as_string(
            hide_password=False)

        engine = create_engine(target_url)
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            session.add(Drug(code="01279", name="PG DRUG 1", insured="است"))
            session.add(Drug(code="01280", name="PG DRUG 2", insured="است"))
            session.commit()
        engine.dispose()

        result = backup_database(database_url=target_url,
                                 output_dir=tmp_path / "pg_backups", keep=5)
        assert result.kind == "postgresql"
        assert result.path.suffix == ".dump"

        engine = create_engine(target_url)
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM drug"))
        engine.dispose()

        restored = restore_database(result.path, database_url=target_url)
        assert restored.kind == "postgresql"
        assert restored.checksum_verified is True
        assert restored.tables["drug"] == 2

        engine = create_engine(target_url)
        with engine.connect() as conn:
            count = conn.execute(text("SELECT COUNT(*) FROM drug")).scalar_one()
        engine.dispose()
        assert count == 2
    finally:
        with admin_engine.connect() as conn:
            conn.execute(text(f"DROP DATABASE IF EXISTS {db_name} WITH (FORCE)"))
        admin_engine.dispose()
