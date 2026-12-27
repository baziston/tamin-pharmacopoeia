"""اتصال SQLAlchemy به پایگاه دادهٔ پروژه.

DATABASE_URL اگر تنظیم شده باشد (مثلاً در docker-compose:
postgresql+psycopg://tamin:tamin@db:5432/tamin) همان استفاده می‌شود.
در نبود آن، برای پیش‌نمایش/توسعه همان SQLite محلی (TAMIN_DB یا data/tamin.db).
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Iterator

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from .models import Base

ROOT = Path(__file__).resolve().parent.parent


def sqlite_path() -> Path:
    return Path(os.environ.get("TAMIN_DB", str(ROOT / "data" / "tamin.db")))


def default_sqlite_url() -> str:
    return f"sqlite:///{sqlite_path().resolve().as_posix()}"


def database_url() -> str:
    return os.environ.get("DATABASE_URL") or default_sqlite_url()


_engines: dict[str, Engine] = {}
_factories: dict[str, sessionmaker[Session]] = {}


def get_engine(url: str | None = None) -> Engine:
    url = url or database_url()
    engine = _engines.get(url)
    if engine is None:
        if url.startswith("sqlite"):
            # اطمینان از وجود پوشه و جدول‌ها برای SQLite محلی/تست‌ها
            path = url.split("sqlite:///", 1)[-1]
            if path and path != ":memory:":
                Path(path).parent.mkdir(parents=True, exist_ok=True)
        engine = create_engine(url, pool_pre_ping=True)
        if engine.dialect.name == "sqlite":
            Base.metadata.create_all(engine)
        _engines[url] = engine
    return engine


def session_factory(url: str | None = None) -> sessionmaker[Session]:
    url = url or database_url()
    fac = _factories.get(url)
    if fac is None:
        fac = sessionmaker(bind=get_engine(url), expire_on_commit=False)
        _factories[url] = fac
    return fac


def get_session() -> Iterator[Session]:
    with session_factory()() as session:
        yield session
