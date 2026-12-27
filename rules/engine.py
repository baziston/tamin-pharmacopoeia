"""موتور ارزیابی قوانین اقلام نسخه در برابر فارماکوپه.

موتور خالص و مستقل از FastAPI/پایگاه داده است: قانون‌ها و قلم/دارو را
می‌گیرد و نتیجهٔ هر بررسی را با یکی از پنج وضعیت برمی‌گرداند:
تأییدشده، ردشده، نیازمند بررسی انسانی، اطلاعات ناکافی، غیرقابل بررسی.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

CONFIRMED = "confirmed"
REJECTED = "rejected"
HUMAN_REVIEW = "human_review"
INSUFFICIENT_INFO = "insufficient_info"
NOT_EVALUABLE = "not_evaluable"

STATUS_LABELS: dict[str, str] = {
    CONFIRMED: "تأییدشده",
    REJECTED: "ردشده",
    HUMAN_REVIEW: "نیازمند بررسی انسانی",
    INSUFFICIENT_INFO: "اطلاعات ناکافی",
    NOT_EVALUABLE: "غیرقابل بررسی",
}

STATUS_PRIORITY: dict[str, int] = {
    CONFIRMED: 0,
    NOT_EVALUABLE: 1,
    INSUFFICIENT_INFO: 2,
    HUMAN_REVIEW: 3,
    REJECTED: 4,
}

CHECK_TYPES: tuple[str, ...] = (
    "barcode_required",
    "e_prescription_only",
    "prescribe_cap",
    "special_disease",
    "insurance",
)

CHECK_TITLES: dict[str, str] = {
    "barcode_required": "نیاز به ثبت بارکد",
    "e_prescription_only": "فقط تجویز الکترونیک",
    "prescribe_cap": "سقف تجویز",
    "special_disease": "صعب‌العلاج",
    "insurance": "وضعیت بیمه",
}

PASS_MESSAGES: dict[str, str] = {
    "barcode_required": "ثبت بارکد برای این دارو لازم نیست.",
    "e_prescription_only": "این دارو محدود به تجویز الکترونیک نیست.",
    "prescribe_cap": "سقف تجویز رعایت شده است.",
    "special_disease": "این دارو صعب‌العلاج نیست.",
    "insurance": "دارو مشمول بیمهٔ پایه است.",
}

# فقط فیلدهای شناخته‌شدهٔ فارماکوپه/قلم برای شرط قانون مجازند.
_DRUG_FLAG_FIELDS = {"barcode_required", "e_prescription_only", "special_disease"}
_ITEM_FLAG_FIELDS = {"is_electronic"}
_DRUG_CAP_FIELDS = {"prescribe_cap_num"}
_DRUG_MAP_FIELDS = {"insured"}


@dataclass(frozen=True)
class RuleData:
    code: str
    version: int
    check_type: str
    source: str
    valid_from: str
    valid_until: str | None
    condition: str
    message: str


@dataclass(frozen=True)
class CheckResult:
    check_type: str
    title: str
    status: str
    status_label: str
    message: str
    rule_code: str | None = None
    rule_version: int | None = None
    source: str | None = None


def active_rules(rules: list[Any], today: str) -> list[Any]:
    """قوانین معتبر در تاریخ داده‌شده؛ برای هر شناسه فقط بالاترین نسخه."""
    latest: dict[str, Any] = {}
    for rule in rules:
        valid_from = getattr(rule, "valid_from", None)
        valid_until = getattr(rule, "valid_until", None)
        if valid_from and str(valid_from) > today:
            continue
        if valid_until and str(valid_until) < today:
            continue
        current = latest.get(rule.code)
        if current is None or int(rule.version) > int(current.version):
            latest[rule.code] = rule
    return sorted(latest.values(), key=lambda r: (str(r.code), int(r.version)))


def aggregate_status(results: list[CheckResult]) -> str:
    """وضعیت کلی یک قلم: بدترین وضعیت میان بررسی‌ها."""
    if not results:
        return NOT_EVALUABLE
    return max((r.status for r in results),
               key=lambda s: STATUS_PRIORITY.get(s, 0))


def _result(check_type: str, rule: Any | None, status: str, message: str) -> CheckResult:
    return CheckResult(
        check_type=check_type,
        title=CHECK_TITLES.get(check_type, check_type),
        status=status,
        status_label=STATUS_LABELS[status],
        message=message,
        rule_code=getattr(rule, "code", None),
        rule_version=getattr(rule, "version", None),
        source=getattr(rule, "source", None),
    )


def _outcome(condition: dict, key: str, default: str) -> str | None:
    value = condition.get(key, default)
    return value if value in STATUS_LABELS else None


def _fmt(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _parse_condition(rule: Any) -> dict | None:
    raw = getattr(rule, "condition", None)
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _eval_flag(check_type: str, rule: Any, cond: dict, drug: Any) -> CheckResult:
    field = cond.get("field")
    if field not in _DRUG_FLAG_FIELDS:
        return _result(check_type, rule, NOT_EVALUABLE,
                       "فیلد شرط در قانون شناخته‌شده نیست.")
    value = getattr(drug, field, None)
    if value is None:
        return _result(check_type, rule, INSUFFICIENT_INFO,
                       f"وضعیت «{CHECK_TITLES[check_type]}» در فارماکوپه نامشخص است.")
    outcome = _outcome(cond, "outcome", HUMAN_REVIEW)
    if outcome is None:
        return _result(check_type, rule, NOT_EVALUABLE,
                       "نتیجهٔ تعریف‌شده در قانون معتبر نیست.")
    expected = cond.get("equals", True)
    if bool(value) == bool(expected):
        message = rule.message if outcome != CONFIRMED else PASS_MESSAGES[check_type]
        return _result(check_type, rule, outcome, message)
    return _result(check_type, rule, CONFIRMED, PASS_MESSAGES[check_type])


def _eval_requires_item_flag(check_type: str, rule: Any, cond: dict,
                             drug: Any, item: Any) -> CheckResult:
    drug_field = cond.get("drug_field")
    item_field = cond.get("item_field", "is_electronic")
    if drug_field not in _DRUG_FLAG_FIELDS or item_field not in _ITEM_FLAG_FIELDS:
        return _result(check_type, rule, NOT_EVALUABLE,
                       "فیلد شرط در قانون شناخته‌شده نیست.")

    required = getattr(drug, drug_field, None)
    if required is None:
        return _result(check_type, rule, INSUFFICIENT_INFO,
                       f"وضعیت «{CHECK_TITLES[check_type]}» در فارماکوپه نامشخص است.")
    if not bool(required):
        return _result(check_type, rule, CONFIRMED, PASS_MESSAGES[check_type])

    item_value = getattr(item, item_field, None)
    if item_value is None:
        missing = _outcome(cond, "missing_outcome", INSUFFICIENT_INFO)
        if missing is None:
            return _result(check_type, rule, NOT_EVALUABLE,
                           "نتیجهٔ تعریف‌شده در قانون معتبر نیست.")
        return _result(
            check_type, rule, missing,
            "نوع تجویز (الکترونیک/غیرالکترونیک) برای این قلم مشخص نیست.",
        )

    if bool(item_value):
        return _result(check_type, rule, CONFIRMED,
                       "تجویز الکترونیک برای این دارو ثبت شده است.")

    outcome = _outcome(cond, "outcome", REJECTED)
    if outcome is None:
        return _result(check_type, rule, NOT_EVALUABLE,
                       "نتیجهٔ تعریف‌شده در قانون معتبر نیست.")
    return _result(check_type, rule, outcome, rule.message)


def _eval_quantity_cap(check_type: str, rule: Any, cond: dict,
                       drug: Any, item: Any) -> CheckResult:
    field = cond.get("drug_field", "prescribe_cap_num")
    if field not in _DRUG_CAP_FIELDS:
        return _result(check_type, rule, NOT_EVALUABLE,
                       "فیلد شرط در قانون شناخته‌شده نیست.")

    if item.quantity is None:
        missing = _outcome(cond, "missing_outcome", INSUFFICIENT_INFO)
        if missing is None:
            return _result(check_type, rule, NOT_EVALUABLE,
                           "نتیجهٔ تعریف‌شده در قانون معتبر نیست.")
        return _result(check_type, rule, missing,
                       "تعداد/مقدار قلم نسخه مشخص نیست.")

    cap_raw = getattr(drug, field, None)
    if cap_raw is None:
        missing = _outcome(cond, "missing_outcome", INSUFFICIENT_INFO)
        if missing is None:
            return _result(check_type, rule, NOT_EVALUABLE,
                           "نتیجهٔ تعریف‌شده در قانون معتبر نیست.")
        return _result(check_type, rule, missing,
                       "سقف تجویز عددی برای این دارو در فارماکوپه ثبت نشده است.")

    try:
        quantity = (item.quantity if isinstance(item.quantity, Decimal)
                    else Decimal(str(item.quantity)))
        cap = cap_raw if isinstance(cap_raw, Decimal) else Decimal(str(cap_raw))
    except (InvalidOperation, ValueError, TypeError):
        return _result(check_type, rule, NOT_EVALUABLE,
                       "مقدار یا سقف تجویز قابل مقایسه نیست.")

    if quantity > cap:
        over = _outcome(cond, "over_outcome", REJECTED)
        if over is None:
            return _result(check_type, rule, NOT_EVALUABLE,
                           "نتیجهٔ تعریف‌شده در قانون معتبر نیست.")
        return _result(
            check_type, rule, over,
            f"{rule.message} (مقدار نسخه: {_fmt(quantity)}، سقف مجاز: {_fmt(cap)})",
        )

    return _result(
        check_type, rule, CONFIRMED,
        f"مقدار نسخه ({_fmt(quantity)}) از سقف مجاز ({_fmt(cap)}) بیشتر نیست.",
    )


def _eval_map(check_type: str, rule: Any, cond: dict, drug: Any) -> CheckResult:
    field = cond.get("field")
    mapping = cond.get("map")
    if field not in _DRUG_MAP_FIELDS or not isinstance(mapping, dict):
        return _result(check_type, rule, NOT_EVALUABLE,
                       "شرط قانون قابل تفسیر نیست.")

    value = getattr(drug, field, None)
    text = "" if value is None else str(value).strip()
    if not text:
        missing = _outcome(cond, "missing_outcome", INSUFFICIENT_INFO)
        if missing is None:
            return _result(check_type, rule, NOT_EVALUABLE,
                           "نتیجهٔ تعریف‌شده در قانون معتبر نیست.")
        return _result(check_type, rule, missing,
                       f"وضعیت «{CHECK_TITLES[check_type]}» در فارماکوپه نامشخص است.")

    entry = mapping.get(text)
    if entry is None:
        unknown = _outcome(cond, "unknown_outcome", NOT_EVALUABLE)
        if unknown is None:
            return _result(check_type, rule, NOT_EVALUABLE,
                           "نتیجهٔ تعریف‌شده در قانون معتبر نیست.")
        return _result(
            check_type, rule, unknown,
            f"مقدار «{text}» برای «{CHECK_TITLES[check_type]}» در قوانین تعریف نشده است.",
        )

    if isinstance(entry, str):
        outcome, custom_message = entry, None
    elif isinstance(entry, dict):
        outcome = entry.get("outcome")
        custom_message = entry.get("message")
    else:
        return _result(check_type, rule, NOT_EVALUABLE,
                       "شرط قانون قابل تفسیر نیست.")

    if outcome not in STATUS_LABELS:
        return _result(check_type, rule, NOT_EVALUABLE,
                       "نتیجهٔ تعریف‌شده در قانون معتبر نیست.")

    if outcome == CONFIRMED:
        message = custom_message or PASS_MESSAGES[check_type]
    else:
        message = custom_message or rule.message
    return _result(check_type, rule, outcome, message)


def _evaluate_rule(check_type: str, rule: Any, drug: Any, item: Any) -> CheckResult:
    cond = _parse_condition(rule)
    if cond is None:
        return _result(check_type, rule, NOT_EVALUABLE,
                       "شرط قانون قابل خواندن نیست.")

    if drug is None:
        return _result(
            check_type, rule, INSUFFICIENT_INFO,
            f"دارو با کد «{item.drug_code}» در فارماکوپه پیدا نشد.",
        )

    kind = cond.get("type")
    if kind == "flag":
        return _eval_flag(check_type, rule, cond, drug)
    if kind == "requires_item_flag":
        return _eval_requires_item_flag(check_type, rule, cond, drug, item)
    if kind == "quantity_cap":
        return _eval_quantity_cap(check_type, rule, cond, drug, item)
    if kind == "map":
        return _eval_map(check_type, rule, cond, drug)
    return _result(check_type, rule, NOT_EVALUABLE,
                   "نوع شرط قانون پشتیبانی نمی‌شود.")


def evaluate_item(drug: Any | None, item: Any, rules: list[Any],
                  today: str) -> list[CheckResult]:
    """ارزیابی یک قلم نسخه با همهٔ قوانین فعال؛ برای هر نوع بررسی دست‌کم یک نتیجه."""
    active = active_rules(rules, today)
    by_type: dict[str, list[Any]] = {}
    for rule in active:
        by_type.setdefault(rule.check_type, []).append(rule)

    results: list[CheckResult] = []
    for check_type in CHECK_TYPES:
        type_rules = by_type.get(check_type, [])
        if not type_rules:
            results.append(CheckResult(
                check_type=check_type,
                title=CHECK_TITLES[check_type],
                status=NOT_EVALUABLE,
                status_label=STATUS_LABELS[NOT_EVALUABLE],
                message=f"قانون فعالی برای بررسی «{CHECK_TITLES[check_type]}» وجود ندارد.",
            ))
            continue
        for rule in type_rules:
            results.append(_evaluate_rule(check_type, rule, drug, item))
    return results
