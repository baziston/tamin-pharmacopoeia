"""اعتبارسنجی کد ملی ایران — تبدیل ارقام و بررسی رقم کنترل."""
from __future__ import annotations

_FA_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def normalize_digits(text: str | None) -> str:
    """ارقام فارسی/عربی را به لاتین تبدیل و فاصلهٔ دو طرف را حذف می‌کند."""
    return (text or "").translate(_FA_DIGITS).strip()


def validate_national_code(raw: str | None) -> tuple[bool, str, str]:
    """خروجی: (معتبر؟، کد یکدست‌شده، پیام فارسی خطا یا رشتهٔ خالی)."""
    code = normalize_digits(raw)
    if len(code) != 10 or not code.isdigit():
        return False, code, "کد ملی باید دقیقاً ۱۰ رقم باشد."
    if len(set(code)) == 1:
        return False, code, "کد ملی نامعتبر است."
    total = sum(int(code[i]) * (10 - i) for i in range(9))
    remainder = total % 11
    check = remainder if remainder < 2 else 11 - remainder
    if check != int(code[9]):
        return False, code, "رقم کنترل کد ملی نامعتبر است."
    return True, code, ""
