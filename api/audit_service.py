"""ثبت رویدادهای امنیتی و ممیزی بدون ذخیرهٔ رمز، کد ملی یا محتوای محرمانه."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy.orm import Session

from db.models import AuditEvent

AUDIT_EVENT_TYPES: dict[str, str] = {
    "login_success": "ورود موفق",
    "login_failed": "ورود ناموفق",
    "logout": "خروج",
    "user_created": "ساخت کاربر",
    "user_updated": "ویرایش کاربر",
    "contract_created": "ساخت قرارداد",
    "contract_updated": "ویرایش قرارداد",
    "prescription_retrieved": "دریافت نسخه",
    "session_error": "خطای نشست",
}


def _trim(value: str | None, limit: int) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return text[:limit]


def record_event(
    session: Session,
    event_type: str,
    *,
    username: str | None = None,
    full_name: str | None = None,
    role: str | None = None,
    description: str | None = None,
    commit: bool = False,
) -> AuditEvent:
    event = AuditEvent(
        event_type=event_type,
        username=_trim(username, 100) or "نامشخص",
        user_full_name=_trim(full_name, 200),
        user_role=_trim(role, 32),
        description=_trim(description, 500),
        created_at=datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
    )
    session.add(event)
    if commit:
        session.commit()
    return event
