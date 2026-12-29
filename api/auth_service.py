"""احراز هویت کاربران و مدیریت نشست‌های امن.

رمزها با PBKDF2-HMAC-SHA256 و نمک تصادفی هش می‌شوند؛ توکن خام نشست فقط در کوکی
HttpOnly مرورگر قرار می‌گیرد و در پایگاه داده هش SHA-256 آن ذخیره می‌شود.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Mapping

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from db.models import AppUser, UserSession

COOKIE_NAME = "tamin_session"
DEFAULT_SESSION_TTL_HOURS = 12.0
_PBKDF2_PREFIX = "pbkdf2_sha256"
_PBKDF2_ITERATIONS = 200_000

ROLE_LABELS = {
    "pharmacist": "مسئول فنی",
    "operator": "اپراتور",
}


def role_label(role: str | None) -> str:
    return ROLE_LABELS.get(role or "", role or "—")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, _PBKDF2_ITERATIONS
    )
    return (f"{_PBKDF2_PREFIX}${_PBKDF2_ITERATIONS}$"
            f"{salt.hex()}${digest.hex()}")


def verify_password(password: str, stored: str | None) -> bool:
    if not stored:
        return False
    try:
        prefix, iterations, salt_hex, digest_hex = stored.split("$", 3)
        if prefix != _PBKDF2_PREFIX:
            return False
        iterations_int = int(iterations)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
    except (ValueError, TypeError):
        return False
    computed = hashlib.pbkdf2_hmac(
        "sha256", (password or "").encode("utf-8"), salt, iterations_int
    )
    return hmac.compare_digest(computed, expected)


_DUMMY_HASH = hash_password("tamin-dummy-password")


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def session_ttl_seconds(env: Mapping[str, str] | None = None) -> int:
    env = env if env is not None else os.environ
    raw = env.get("TAMIN_SESSION_TTL_HOURS")
    try:
        hours = float(raw) if raw is not None and str(raw).strip() else DEFAULT_SESSION_TTL_HOURS
        if hours <= 0:
            raise ValueError
    except (TypeError, ValueError):
        hours = DEFAULT_SESSION_TTL_HOURS
    return int(hours * 3600)


def authenticate_user(session: Session, username: str,
                      password: str) -> AppUser | None:
    username = (username or "").strip()
    if not username or not password:
        return None
    user = session.scalar(select(AppUser).where(AppUser.username == username))
    if user is None:
        verify_password(password, _DUMMY_HASH)
        return None
    if not user.is_active:
        return None
    if not verify_password(password, user.password_hash):
        return None
    return user


def create_session(session: Session, user: AppUser,
                   ttl_seconds: int) -> tuple[str, str]:
    token = secrets.token_urlsafe(32)
    now = _now()
    expires = now + timedelta(seconds=ttl_seconds)
    now_iso = now.isoformat()
    expires_iso = expires.isoformat()
    session.add(UserSession(
        token_hash=hash_token(token),
        user_id=user.id,
        created_at=now_iso,
        expires_at=expires_iso,
        revoked_at=None,
    ))
    user.last_login_at = now_iso
    session.commit()
    return token, expires_iso


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def resolve_session(session: Session, token: str | None) -> AppUser | None:
    if not token:
        return None
    row = session.execute(
        select(UserSession, AppUser)
        .join(AppUser, AppUser.id == UserSession.user_id)
        .where(UserSession.token_hash == hash_token(token))
    ).first()
    if row is None:
        return None
    user_session, user = row
    if user_session.revoked_at:
        return None
    expires = _parse_iso(user_session.expires_at)
    if expires is None or expires <= _now():
        return None
    if not user.is_active:
        return None
    return user


def session_user_for_log(session: Session, token: str | None) -> AppUser | None:
    """کاربر متصل به توکن را حتی اگر نشست منقضی/باطل/غیرفعال باشد برمی‌گرداند."""
    if not token:
        return None
    row = session.execute(
        select(AppUser)
        .join(UserSession, UserSession.user_id == AppUser.id)
        .where(UserSession.token_hash == hash_token(token))
    ).first()
    return row[0] if row else None


def revoke_session(session: Session, token: str | None) -> bool:
    if not token:
        return False
    user_session = session.scalar(
        select(UserSession).where(UserSession.token_hash == hash_token(token))
    )
    if user_session is None:
        return False
    if user_session.revoked_at is None:
        user_session.revoked_at = _now().isoformat()
        session.commit()
    return True


def ensure_initial_admin(session: Session,
                         env: Mapping[str, str] | None = None) -> AppUser | None:
    env = env if env is not None else os.environ
    username = (env.get("TAMIN_ADMIN_USERNAME") or "").strip()
    password = env.get("TAMIN_ADMIN_PASSWORD") or ""
    if not username or not password:
        return None

    existing = session.scalar(select(AppUser).where(AppUser.username == username))
    if existing is not None:
        return existing

    full_name = (env.get("TAMIN_ADMIN_FULL_NAME") or "مدیر سامانه").strip() or "مدیر سامانه"
    user = AppUser(
        username=username,
        password_hash=hash_password(password),
        full_name=full_name,
        role="pharmacist",
        is_active=True,
        created_at=_now().isoformat(),
        last_login_at=None,
    )
    session.add(user)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        return session.scalar(select(AppUser).where(AppUser.username == username))
    session.refresh(user)
    return user
