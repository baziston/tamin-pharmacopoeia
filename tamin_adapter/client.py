"""کلاینت آداپتور دریافت نسخه از سامانهٔ تأمین اجتماعی.

این ماژول هیچ آدرس، رمز یا نشست ثابتی در خود ندارد: آدرس سرویس، روش ورود،
اطلاعات نشست و نقشهٔ فیلدها از تنظیمات محیطی یا فایل‌های معرفی‌شده خوانده
می‌شوند. پاسخ خام سرویس دست‌نخورده برگردانده می‌شود تا در پایگاه داده ذخیره
شود و هیچ فیلدی حدس زده نمی‌شود؛ فیلد ناموجود «نامشخص» می‌ماند.
"""
from __future__ import annotations

import json
import ssl
import urllib.error
import urllib.request
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Callable
from urllib.parse import urlencode

from .config import AdapterConfig, ConfigError, load_config

UNKNOWN = "نامشخص"

_DIGIT_TRANS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")

DEFAULT_HEADER_PATHS: dict[str, list[str]] = {
    "patient_name": ["patient_name", "patient.full_name", "patient.name", "نام بیمار"],
    "prescription_date": ["prescription_date", "prescription.date", "date", "تاریخ نسخه"],
    "doctor_name": ["doctor_name", "doctor.name", "physician_name", "نام پزشک"],
    "doctor_specialty": ["doctor_specialty", "doctor.specialty", "specialty", "تخصص پزشک"],
    "upstream_status": ["prescription_status", "status", "وضعیت نسخه"],
}

DEFAULT_ITEM_PATHS: dict[str, list[str]] = {
    "drug_code": ["drug_code", "code", "drug_id", "drug.code", "کد دارو"],
    "drug_name": ["drug_name", "name", "drug.name", "نام دارو"],
    "quantity": ["quantity", "qty", "count", "amount", "تعداد"],
    "is_electronic": ["is_electronic", "electronic", "isElectronic", "e_prescription",
                      "prescription_type", "نوع تجویز"],
}

DEFAULT_ITEMS_PATHS: list[str] = [
    "items", "drugs", "prescription_items", "medications", "اقلام",
    "data.items", "data.drugs", "result.items",
]

_CHALLENGE_STATUSES = {
    "captcha_required", "captcha", "otp_required", "otp", "login_required",
    "needs_login", "unauthenticated", "manual_verification_required", "challenge",
}

_CHALLENGE_FLAG_KEYS = {
    "captcha_required": "captcha",
    "captcha_needed": "captcha",
    "otp_required": "otp",
    "needs_otp": "otp",
    "needs_login": "login",
    "login_required": "login",
    "unauthenticated": "login",
    "manual_verification_required": "manual",
}


@dataclass(frozen=True)
class RetrievedItem:
    drug_code: str = UNKNOWN
    drug_name: str = UNKNOWN
    quantity: Decimal | None = None
    is_electronic: bool | None = None


@dataclass(frozen=True)
class NormalizedPrescription:
    patient_name: str = UNKNOWN
    prescription_date: str = UNKNOWN
    doctor_name: str = UNKNOWN
    doctor_specialty: str = UNKNOWN
    upstream_status: str = UNKNOWN
    items: tuple[RetrievedItem, ...] = ()


@dataclass(frozen=True)
class RetrievalOutcome:
    status: str  # success | awaiting_manual | needs_session | failed
    message: str
    raw_response: str | None = None
    http_status: int | None = None
    items: tuple[RetrievedItem, ...] = ()
    patient_name: str = UNKNOWN
    prescription_date: str = UNKNOWN
    doctor_name: str = UNKNOWN
    doctor_specialty: str = UNKNOWN
    upstream_status: str = UNKNOWN


def normalize_digits(value: Any) -> str:
    return str("" if value is None else value).translate(_DIGIT_TRANS).strip()


def _text(value: Any) -> str:
    if value is None:
        return UNKNOWN
    if isinstance(value, bool):
        return "بله" if value else "خیر"
    if isinstance(value, (dict, list)):
        text = json.dumps(value, ensure_ascii=False)
    else:
        text = str(value)
    text = text.strip()
    return text if text else UNKNOWN


def _quantity(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    text = normalize_digits(value).replace(",", "").replace("٬", "")
    if not text:
        return None
    try:
        result = Decimal(text)
    except (InvalidOperation, ValueError):
        return None
    if not result.is_finite() or result <= 0:
        return None
    return result


def _electronic(value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return True if value == 1 else False if value == 0 else None
    text = normalize_digits(value).lower()
    if not text:
        return None
    if text in {"1", "true", "yes", "y", "بله", "الکترونیک", "electronic", "e"}:
        return True
    if text in {"0", "false", "no", "n", "خیر", "کاغذی", "غیرالکترونیک", "paper"}:
        return False
    return None


def _get_path(obj: Any, path: str) -> Any:
    current = obj
    for part in str(path).split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list):
            try:
                current = current[int(part)]
            except (ValueError, IndexError):
                return None
        else:
            return None
    return current


def _lookup(payload: Any, paths: list[str]) -> Any:
    roots: list[Any] = [payload]
    if isinstance(payload, dict):
        for key in ("data", "result"):
            if isinstance(payload.get(key), dict):
                roots.append(payload[key])
    for root in roots:
        for path in paths:
            value = _get_path(root, path)
            if value is not None and value != "":
                return value
    return None


def _candidate_paths(override: Any, defaults: list[str]) -> list[str]:
    if isinstance(override, str) and override.strip():
        return [override.strip()]
    if isinstance(override, list):
        cleaned = [str(item).strip() for item in override if str(item).strip()]
        if cleaned:
            return cleaned
    return defaults


def _challenge_message(payload: Any) -> str | None:
    roots: list[dict] = []
    if isinstance(payload, dict):
        roots.append(payload)
        for key in ("data", "result"):
            if isinstance(payload.get(key), dict):
                roots.append(payload[key])
    if not roots:
        return None

    kind: str | None = None
    for root in roots:
        for flag, flag_kind in _CHALLENGE_FLAG_KEYS.items():
            if root.get(flag) is True:
                kind = kind or flag_kind
        status = str(root.get("status") or root.get("result") or "").strip().lower()
        if status in _CHALLENGE_STATUSES:
            if "captcha" in status:
                kind = kind or "captcha"
            elif "otp" in status:
                kind = kind or "otp"
            elif "login" in status or "unauthenticated" in status:
                kind = kind or "login"
            else:
                kind = kind or "manual"
        challenge = root.get("challenge")
        if challenge:
            text = (json.dumps(challenge, ensure_ascii=False)
                    if isinstance(challenge, (dict, list)) else str(challenge)).lower()
            if "captcha" in text or "کپچا" in text:
                kind = kind or "captcha"
            elif "otp" in text or "یک‌بار" in text or "یکبار" in text:
                kind = kind or "otp"
            elif "login" in text or "ورود" in text:
                kind = kind or "login"
            else:
                kind = kind or "manual"

    if kind is None:
        return None
    if kind == "captcha":
        return ("سامانهٔ تأمین ورود دستی (CAPTCHA) را درخواست کرده است؛ پس از انجام آن "
                "در سامانه و به‌روزرسانی نشست، دریافت را دوباره اجرا کنید.")
    if kind == "otp":
        return ("سامانهٔ تأمین کد یک‌بارمصرف را درخواست کرده است؛ پس از ورود دستی در "
                "سامانه و به‌روزرسانی نشست، دریافت را دوباره اجرا کنید.")
    if kind == "login":
        return ("نشست سامانهٔ تأمین معتبر نیست؛ لطفاً وارد سامانه شوید و اطلاعات نشست "
                "را به‌روزرسانی کنید.")
    return ("سامانهٔ تأمین ورود دستی را درخواست کرده است؛ پس از انجام آن در سامانه، "
            "دریافت را دوباره اجرا کنید.")


def normalize_prescription_payload(
    payload: Any,
    field_map: dict | None = None,
) -> NormalizedPrescription:
    """تبدیل پاسخ سرویس به ساختار داخلی؛ فیلد ناموجود «نامشخص» می‌ماند."""
    if not isinstance(payload, (dict, list)):
        raise ValueError("پاسخ سرویس دریافت نسخه قابل تفسیر نیست.")

    header_override = field_map.get("header") if isinstance(field_map, dict) else None
    item_override = field_map.get("item") if isinstance(field_map, dict) else None
    if not isinstance(header_override, dict):
        header_override = {}
    if not isinstance(item_override, dict):
        item_override = {}

    header_values: dict[str, str] = {}
    for logical, defaults in DEFAULT_HEADER_PATHS.items():
        paths = _candidate_paths(header_override.get(logical), defaults)
        header_values[logical] = _text(_lookup(payload, paths))

    if isinstance(field_map, dict) and field_map.get("items_path"):
        items_paths = _candidate_paths(field_map.get("items_path"), DEFAULT_ITEMS_PATHS)
    else:
        items_paths = DEFAULT_ITEMS_PATHS
    raw_items = _lookup(payload, items_paths)
    if raw_items is None:
        raise ValueError("فهرست اقلام در پاسخ سرویس پیدا نشد.")
    if isinstance(raw_items, dict):
        raw_items = [raw_items]
    if not isinstance(raw_items, list):
        raise ValueError("فهرست اقلام در پاسخ سرویس قابل تفسیر نیست.")

    items: list[RetrievedItem] = []
    for raw_item in raw_items:
        data = raw_item if isinstance(raw_item, dict) else {}

        def item_value(logical: str) -> Any:
            paths = _candidate_paths(item_override.get(logical),
                                     DEFAULT_ITEM_PATHS[logical])
            return _lookup(data, paths)

        code = normalize_digits(item_value("drug_code"))
        items.append(RetrievedItem(
            drug_code=code or UNKNOWN,
            drug_name=_text(item_value("drug_name")),
            quantity=_quantity(item_value("quantity")),
            is_electronic=_electronic(item_value("is_electronic")),
        ))

    return NormalizedPrescription(
        patient_name=header_values["patient_name"],
        prescription_date=header_values["prescription_date"],
        doctor_name=header_values["doctor_name"],
        doctor_specialty=header_values["doctor_specialty"],
        upstream_status=header_values["upstream_status"],
        items=tuple(items),
    )


def _error_detail(raw_text: str) -> str:
    try:
        parsed = json.loads(raw_text)
    except (TypeError, ValueError):
        return ""
    if isinstance(parsed, dict):
        for key in ("detail", "message"):
            value = parsed.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:300]
    return ""


def _build_request(config: AdapterConfig, national_code: str,
                   tracking_code: str) -> urllib.request.Request:
    headers = {"Accept": "application/json", **config.headers}
    if config.method == "GET":
        query = urlencode({
            config.national_code_field: national_code,
            config.tracking_code_field: tracking_code,
        })
        separator = "&" if "?" in config.url else "?"
        url = f"{config.url}{separator}{query}"
        data = None
    else:
        url = config.url
        body = {
            config.national_code_field: national_code,
            config.tracking_code_field: tracking_code,
        }
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        if not any(key.lower() == "content-type" for key in headers):
            headers["Content-Type"] = "application/json"
    return urllib.request.Request(url, data=data, headers=headers,
                                  method=config.method)


def retrieve_prescription(
    national_code: str,
    tracking_code: str,
    config: AdapterConfig | None = None,
    opener: Callable[..., Any] | None = None,
) -> RetrievalOutcome:
    """دریافت نسخه از سرویس تنظیم‌شده؛ هیچ تلاشی برای دور زدن ورود/CAPTCHA نمی‌شود."""
    if config is None:
        try:
            config = load_config()
        except ConfigError as exc:
            return RetrievalOutcome(status="failed", message=str(exc))

    if not config.url:
        return RetrievalOutcome(
            status="failed",
            message="آدرس سرویس دریافت نسخه تنظیم نشده است (TAMIN_PRESCRIPTION_URL).",
        )

    national = normalize_digits(national_code)
    tracking = normalize_digits(tracking_code)
    if not national or not tracking:
        return RetrievalOutcome(
            status="failed",
            message="کد ملی و کد رهگیری نسخه برای دریافت الزامی است.",
        )

    request = _build_request(config, national, tracking)
    context = None if config.verify_tls else ssl._create_unverified_context()
    do_open = opener or urllib.request.urlopen

    raw_text: str | None = None
    http_status: int | None = None
    try:
        if opener is None:
            response = do_open(request, timeout=config.timeout, context=context)
        else:
            response = do_open(request, timeout=config.timeout, context=context)
        try:
            http_status = int(getattr(response, "status", None)
                              or response.getcode())
            raw_bytes = response.read()
        finally:
            close = getattr(response, "close", None)
            if close:
                close()
        raw_text = (raw_bytes.decode("utf-8", errors="replace")
                    if isinstance(raw_bytes, bytes) else str(raw_bytes))
    except urllib.error.HTTPError as exc:
        http_status = int(exc.code)
        try:
            raw_bytes = exc.read()
            raw_text = (raw_bytes.decode("utf-8", errors="replace")
                        if isinstance(raw_bytes, bytes) else str(raw_bytes))
        except OSError:
            raw_text = None
    except (urllib.error.URLError, TimeoutError, OSError):
        return RetrievalOutcome(
            status="failed",
            message=("اتصال به سرویس دریافت نسخه برقرار نشد؛ اتصال شبکه و آدرس "
                     "سرویس را بررسی کنید."),
        )

    if http_status in (401, 403):
        return RetrievalOutcome(
            status="needs_session",
            message=("نشست سامانهٔ تأمین معتبر یا مجاز نیست؛ لطفاً دوباره وارد "
                     "سامانه شوید و اطلاعات نشست را به‌روزرسانی کنید."),
            raw_response=raw_text,
            http_status=http_status,
        )

    if http_status < 200 or http_status >= 300:
        detail = _error_detail(raw_text or "")
        message = f"سرویس دریافت نسخه خطای {http_status} برگرداند."
        if detail:
            message += f" {detail}"
        return RetrievalOutcome(
            status="failed",
            message=message,
            raw_response=raw_text,
            http_status=http_status,
        )

    try:
        payload = json.loads(raw_text or "")
    except (TypeError, ValueError):
        return RetrievalOutcome(
            status="failed",
            message="پاسخ سرویس دریافت نسخه قابل خواندن نبود (JSON نامعتبر).",
            raw_response=raw_text,
            http_status=http_status,
        )

    challenge = _challenge_message(payload)
    if challenge:
        return RetrievalOutcome(
            status="awaiting_manual",
            message=challenge,
            raw_response=raw_text,
            http_status=http_status,
        )

    try:
        normalized = normalize_prescription_payload(payload, config.field_map)
    except ValueError as exc:
        return RetrievalOutcome(
            status="failed",
            message=f"ساختار پاسخ سرویس دریافت نسخه شناسایی نشد: {exc}",
            raw_response=raw_text,
            http_status=http_status,
        )

    count = len(normalized.items)
    message = ("نسخه از سامانهٔ تأمین دریافت شد؛ "
               f"{count} قلم در نسخه ثبت شد.")
    return RetrievalOutcome(
        status="success",
        message=message,
        raw_response=raw_text,
        http_status=http_status,
        items=normalized.items,
        patient_name=normalized.patient_name,
        prescription_date=normalized.prescription_date,
        doctor_name=normalized.doctor_name,
        doctor_specialty=normalized.doctor_specialty,
        upstream_status=normalized.upstream_status,
    )
