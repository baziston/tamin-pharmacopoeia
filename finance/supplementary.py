"""محاسبهٔ سهم بیمهٔ تکمیلی پس از سهم بیمار بیمهٔ پایه با Decimal.

قاعدهٔ محاسبه (همه به ریال، با همان قاعدهٔ گرد کردن ماژول بیمهٔ پایه):
- مبلغ قابل پوشش هر قلم = سهم بیمار بیمهٔ پایهٔ همان قلم.
- اگر کد دارو در استثناهای قرارداد باشد، سهم تکمیلی صفر است و سهم بیمار
  بیمهٔ پایه به‌طور کامل بر عهدهٔ بیمار می‌ماند.
- فرانشیز درصدی از مبلغ قابل پوشش است که بیمار خود می‌پردازد:
  مبلغ پیش از سقف = سهم بیمار پایه × (۱۰۰ − فرانشیز) ÷ ۱۰۰، گردشده با
  ``ROUND_HALF_UP`` به ریال کامل.
- سقف تعهد قرارداد برای کل نسخه است و به ترتیب اقلام مصرف می‌شود:
  سهم تکمیلی هر قلم = کمینهٔ مبلغ پیش از سقف و سقف باقی‌مانده.
- سهم نهایی بیمار = سهم بیمار بیمهٔ پایه − سهم بیمهٔ تکمیلی.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Iterable, Sequence

from .base_insurance import round_rial

_HUNDRED = Decimal("100")
_ZERO = Decimal("0")


@dataclass(frozen=True)
class SupplementaryLine:
    drug_code: str
    base_patient_share_rial: int | None
    supplementary_share_rial: int | None
    final_patient_share_rial: int | None
    excluded: bool
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class SupplementaryResult:
    contract_id: int | None
    contract_name: str | None
    coverage_cap_rial: int | None
    franchise_percent: Decimal | None
    lines: tuple[SupplementaryLine, ...]
    total_base_patient_share_rial: int | None
    total_supplementary_rial: int | None
    total_final_patient_share_rial: int | None
    remaining_cap_rial: int | None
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


def _whole_int(value, name: str) -> int:
    number = _to_decimal(value, name)
    if number != number.to_integral_value():
        raise ValueError(f"{name} باید عدد صحیح ریالی باشد.")
    return int(number)


def _normalize_excluded(excluded_drug_codes: Iterable[str]) -> set[str]:
    return {str(code).strip() for code in excluded_drug_codes if str(code).strip()}


def calculate_without_contract(
    base_items: Sequence[tuple[str, int | None]],
) -> SupplementaryResult:
    """نتیجهٔ نسخه بدون بیمهٔ تکمیلی: سهم تکمیلی صفر و سهم نهایی = سهم بیمهٔ پایه."""
    lines: list[SupplementaryLine] = []
    warnings: list[str] = []
    total_base = 0
    total_final = 0
    all_calculable = True

    for drug_code, base_patient in base_items:
        if base_patient is None:
            all_calculable = False
            lines.append(SupplementaryLine(
                drug_code=drug_code,
                base_patient_share_rial=None,
                supplementary_share_rial=None,
                final_patient_share_rial=None,
                excluded=False,
                warnings=("سهم بیمار بیمهٔ پایه برای این قلم قابل محاسبه نیست.",),
            ))
            continue
        share = _whole_int(base_patient, "سهم بیمار بیمهٔ پایه")
        if share < 0:
            raise ValueError("سهم بیمار بیمهٔ پایه نباید منفی باشد.")
        total_base += share
        total_final += share
        lines.append(SupplementaryLine(
            drug_code=drug_code,
            base_patient_share_rial=share,
            supplementary_share_rial=0,
            final_patient_share_rial=share,
            excluded=False,
        ))

    if not all_calculable:
        warnings.append(
            "سهم بیمار برای برخی اقلام به دلیل نبود دادهٔ بیمهٔ پایه قابل محاسبه نیست."
        )
    return SupplementaryResult(
        contract_id=None,
        contract_name=None,
        coverage_cap_rial=None,
        franchise_percent=None,
        lines=tuple(lines),
        total_base_patient_share_rial=total_base if all_calculable else None,
        total_supplementary_rial=0 if all_calculable else None,
        total_final_patient_share_rial=total_final if all_calculable else None,
        remaining_cap_rial=None,
        warnings=tuple(warnings),
    )


def calculate_supplementary(
    base_items: Sequence[tuple[str, int | None]],
    coverage_cap_rial,
    franchise_percent,
    excluded_drug_codes: Iterable[str] = (),
    *,
    contract_id: int | None = None,
    contract_name: str | None = None,
) -> SupplementaryResult:
    """محاسبهٔ سهم بیمهٔ تکمیلی برای همهٔ اقلام نسخه با سقف و فرانشیز قرارداد."""
    cap = _whole_int(coverage_cap_rial, "سقف تعهد")
    if cap < 0:
        raise ValueError("سقف تعهد نباید منفی باشد.")
    franchise = _to_decimal(franchise_percent, "فرانشیز")
    if franchise < 0 or franchise > _HUNDRED:
        raise ValueError("فرانشیز باید بین ۰ تا ۱۰۰ درصد باشد.")

    excluded = _normalize_excluded(excluded_drug_codes)
    remaining_cap = cap
    lines: list[SupplementaryLine] = []
    warnings: list[str] = []
    total_base = 0
    total_supplementary = 0
    total_final = 0
    all_calculable = True

    for drug_code, base_patient in base_items:
        code = str(drug_code).strip()
        is_excluded = code in excluded

        if base_patient is None:
            all_calculable = False
            lines.append(SupplementaryLine(
                drug_code=code,
                base_patient_share_rial=None,
                supplementary_share_rial=None,
                final_patient_share_rial=None,
                excluded=is_excluded,
                warnings=("سهم بیمار بیمهٔ پایه برای این قلم قابل محاسبه نیست.",),
            ))
            continue

        share = _whole_int(base_patient, "سهم بیمار بیمهٔ پایه")
        if share < 0:
            raise ValueError("سهم بیمار بیمهٔ پایه نباید منفی باشد.")
        total_base += share

        if is_excluded:
            total_final += share
            lines.append(SupplementaryLine(
                drug_code=code,
                base_patient_share_rial=share,
                supplementary_share_rial=0,
                final_patient_share_rial=share,
                excluded=True,
                warnings=("این دارو در استثناهای قرارداد است؛ سهم بیمهٔ تکمیلی صفر است.",),
            ))
            continue

        after_franchise = round_rial(Decimal(share) * (_HUNDRED - franchise) / _HUNDRED)
        supplementary = min(after_franchise, remaining_cap)
        remaining_cap -= supplementary
        final_patient = share - supplementary
        total_supplementary += supplementary
        total_final += final_patient

        line_warnings: list[str] = []
        if supplementary < after_franchise:
            line_warnings.append(
                "سقف تعهد قرارداد برای پوشش کامل این قلم کافی نبود."
            )
            warnings.append("سقف تعهد قرارداد در بخشی از اقلام مصرف شد.")

        lines.append(SupplementaryLine(
            drug_code=code,
            base_patient_share_rial=share,
            supplementary_share_rial=supplementary,
            final_patient_share_rial=final_patient,
            excluded=False,
            warnings=tuple(line_warnings),
        ))

    if not all_calculable:
        warnings.append(
            "سهم بیمار برای برخی اقلام به دلیل نبود دادهٔ بیمهٔ پایه قابل محاسبه نیست."
        )
    # هشدار سقف فقط یک بار در سطح نسخه بیاید.
    unique_warnings = tuple(dict.fromkeys(warnings))

    return SupplementaryResult(
        contract_id=contract_id,
        contract_name=contract_name,
        coverage_cap_rial=cap,
        franchise_percent=franchise,
        lines=tuple(lines),
        total_base_patient_share_rial=total_base if all_calculable else None,
        total_supplementary_rial=total_supplementary if all_calculable else None,
        total_final_patient_share_rial=total_final if all_calculable else None,
        remaining_cap_rial=remaining_cap,
        warnings=unique_warnings,
    )
