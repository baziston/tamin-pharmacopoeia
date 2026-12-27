"""قوانین پیش‌فرض نسخه‌بندی‌شده بر پایهٔ فیلدهای فارماکوپهٔ تأمین اجتماعی."""
from __future__ import annotations

import json
from datetime import date, datetime, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from db.models import Rule

_SOURCE_BASE = (
    "فهرست دارویی تأمین اجتماعی — "
    "https://darman.tamin.ir/Forms/Public/Druglist.aspx"
)

DEFAULT_RULES: list[dict] = [
    {
        "code": "RX-BARCODE-REQUIRED",
        "check_type": "barcode_required",
        "source": f"{_SOURCE_BASE} — ستون «ثبت بارکد»",
        "condition": {
            "type": "flag",
            "field": "barcode_required",
            "equals": True,
            "outcome": "human_review",
        },
        "message": "این دارو نیاز به ثبت بارکد اصالت دارد؛ بارکد را پیش از تحویل ثبت کنید.",
    },
    {
        "code": "RX-EPRESCRIPTION-ONLY",
        "check_type": "e_prescription_only",
        "source": f"{_SOURCE_BASE} — ستون «فقط الکترونیک»",
        "condition": {
            "type": "requires_item_flag",
            "drug_field": "e_prescription_only",
            "item_field": "is_electronic",
            "outcome": "rejected",
            "missing_outcome": "insufficient_info",
        },
        "message": "این دارو فقط با تجویز الکترونیک قابل تحویل است.",
    },
    {
        "code": "RX-PRESCRIBE-CAP",
        "check_type": "prescribe_cap",
        "source": f"{_SOURCE_BASE} — ستون «سقف تجویز»",
        "condition": {
            "type": "quantity_cap",
            "drug_field": "prescribe_cap_num",
            "over_outcome": "rejected",
            "missing_outcome": "insufficient_info",
        },
        "message": "مقدار تجویزشده بیش از سقف مجاز این دارو است.",
    },
    {
        "code": "RX-SPECIAL-DISEASE",
        "check_type": "special_disease",
        "source": f"{_SOURCE_BASE} — ستون «صعب‌العلاج»",
        "condition": {
            "type": "flag",
            "field": "special_disease",
            "equals": True,
            "outcome": "human_review",
        },
        "message": "این دارو صعب‌العلاج است و تحویل آن نیازمند بررسی انسانی است.",
    },
    {
        "code": "RX-INSURANCE-STATUS",
        "check_type": "insurance",
        "source": f"{_SOURCE_BASE} — ستون «وضعیت بیمه»",
        "condition": {
            "type": "map",
            "field": "insured",
            "map": {
                "است": {"outcome": "confirmed"},
                "نیست": {
                    "outcome": "rejected",
                    "message": "این دارو مشمول بیمهٔ پایه نیست.",
                },
                "صرفا مشمول یارانه دولت": {
                    "outcome": "human_review",
                    "message": "این دارو فقط مشمول یارانهٔ دولت است؛ نیازمند بررسی انسانی است.",
                },
            },
            "missing_outcome": "insufficient_info",
            "unknown_outcome": "not_evaluable",
        },
        "message": "وضعیت بیمهٔ این دارو با پوشش بیمهٔ پایه سازگار نیست؛ جزئیات را بررسی کنید.",
    },
]


def ensure_default_rules(session: Session) -> None:
    """درج نسخهٔ اول قوانین پیش‌فرض برای شناسه‌هایی که هنوز هیچ نسخه‌ای ندارند."""
    existing = set(session.scalars(select(Rule.code)).all())
    missing = [spec for spec in DEFAULT_RULES if spec["code"] not in existing]
    if not missing:
        return

    today = date.today().isoformat()
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    for spec in missing:
        session.add(Rule(
            code=spec["code"],
            version=1,
            check_type=spec["check_type"],
            source=spec["source"],
            valid_from=today,
            valid_until=None,
            condition=json.dumps(spec["condition"], ensure_ascii=False),
            message=spec["message"],
            created_at=now,
        ))
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
