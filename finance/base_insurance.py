"""محاسبهٔ سهم بیمهٔ پایه برای یک قلم نسخه با Decimal.

قاعدهٔ گرد کردن (مشخص و آزمون‌شده):
- همهٔ محاسبات میانی با ``Decimal`` انجام می‌شود (بدون float).
- هر مبلغ ریالی نهایی به نزدیک‌ترین ریال کامل با ``ROUND_HALF_UP`` گرد می‌شود
  (۰٫۵ ریال به بالا گرد می‌شود).
- سهم بیمار از باقیماندهٔ «مبلغ کل − سهم سازمان − یارانه» به دست می‌آید تا
  جمع سه سهم همیشه دقیقاً برابر مبلغ کل باشد.

فرمول هر قلم دارو (بر اساس فیلدهای فارماکوپه، همه به ریال):
- مبلغ کل       = جمع مورد قبول سازمان × تعداد
- یارانه        = (جمع مورد قبول سازمان − قیمت بدون یارانه) × تعداد
- سهم سازمان    = قیمت بدون یارانه × درصد سازمان / ۱۰۰ × تعداد
- سهم بیمار     = مبلغ کل − سهم سازمان − یارانه

اگر «جمع مورد قبول سازمان» کمتر از «قیمت بدون یارانه» باشد، یارانه صفر گرفته
می‌شود و هشدار ثبت می‌گردد. اگر سهم سازمان و یارانه از مبلغ کل بیشتر شوند،
سهم سازمان به سقف مبلغ کل محدود و هشدار ثبت می‌شود.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

_RIAL_UNIT = Decimal("1")
_HUNDRED = Decimal("100")
_ZERO = Decimal("0")


@dataclass(frozen=True)
class BaseInsuranceResult:
    quantity: Decimal
    total_rial: int
    org_share_rial: int
    subsidy_rial: int
    patient_share_rial: int
    warnings: tuple[str, ...] = ()


def _to_decimal(value, name: str) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{name} عدد معتبر نیست.")
    if isinstance(value, Decimal):
        result = value
    else:
        try:
            result = Decimal(str(value))
        except (InvalidOperation, ValueError, TypeError):
            raise ValueError(f"{name} عدد معتبر نیست.") from None
    if not result.is_finite():
        raise ValueError(f"{name} عدد معتبر نیست.")
    return result


def round_rial(value: Decimal) -> int:
    """گرد کردن مبلغ ریالی به ریال کامل با قاعدهٔ ROUND_HALF_UP."""
    return int(_to_decimal(value, "مبلغ").quantize(_RIAL_UNIT,
                                                   rounding=ROUND_HALF_UP))


def calculate_base_insurance(
    price_without_subsidy,
    org_share_percent,
    org_accepted_total,
    quantity,
) -> BaseInsuranceResult:
    """محاسبهٔ مبلغ کل، سهم سازمان، یارانه و سهم بیمار برای یک قلم نسخه."""
    price = _to_decimal(price_without_subsidy, "قیمت بدون یارانه")
    percent = _to_decimal(org_share_percent, "درصد سازمان")
    accepted = _to_decimal(org_accepted_total, "جمع مورد قبول سازمان")
    qty = _to_decimal(quantity, "تعداد/مقدار")

    if price < 0:
        raise ValueError("قیمت بدون یارانه نباید منفی باشد.")
    if accepted < 0:
        raise ValueError("جمع مورد قبول سازمان نباید منفی باشد.")
    if qty <= 0:
        raise ValueError("تعداد/مقدار باید بزرگ‌تر از صفر باشد.")
    if percent < 0 or percent > _HUNDRED:
        raise ValueError("درصد سازمان باید بین ۰ تا ۱۰۰ باشد.")

    warnings: list[str] = []

    total = round_rial(accepted * qty)

    subsidy_per_unit = accepted - price
    if subsidy_per_unit < 0:
        warnings.append(
            "جمع مورد قبول سازمان کمتر از قیمت بدون یارانه است؛ یارانه صفر در نظر گرفته شد."
        )
        subsidy_per_unit = _ZERO
    subsidy = round_rial(subsidy_per_unit * qty)

    org_share = round_rial(price * percent / _HUNDRED * qty)
    if org_share + subsidy > total:
        warnings.append(
            "سهم سازمان و یارانه از مبلغ کل بیشتر شد؛ سهم سازمان به سقف مبلغ کل محدود شد."
        )
        org_share = max(total - subsidy, 0)

    patient_share = total - org_share - subsidy

    return BaseInsuranceResult(
        quantity=qty,
        total_rial=total,
        org_share_rial=org_share,
        subsidy_rial=subsidy,
        patient_share_rial=patient_share,
        warnings=tuple(warnings),
    )
