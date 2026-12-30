"""اعتبارسنجی کد ملی ایران و بارکد اصالت — تبدیل ارقام و بررسی ورودی."""
from __future__ import annotations

import re

_FA_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_BARCODE_RE = re.compile(r"^[0-9A-Za-z_-]+$")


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


def validate_barcode(raw: str | None) -> tuple[bool, str, str]:
    """خروجی: (معتبر؟، بارکد یکدست‌شده، پیام فارسی خطا یا رشتهٔ خالی)."""
    barcode = normalize_digits(raw)
    if not barcode:
        return False, "", "بارکد را وارد کنید."
    if len(barcode) > 64:
        return False, barcode, "بارکد نباید بیش از ۶۴ نویسه باشد."
    if not _BARCODE_RE.match(barcode):
        return False, barcode, (
            "بارکد فقط می‌تواند شامل رقم، حرف لاتین، خط تیره یا زیرخط باشد."
        )
    return True, barcode, ""
