"""Versioned rules used by reconciliation consumers and local budget review."""

from datetime import date
from typing import Any

RULES_VERSION = "1.0"


def rules_document() -> dict[str, Any]:
    """Describe the evidence gates a consumer must apply before auto confirmation."""
    return {
        "version": RULES_VERSION,
        "auto_confirmation": {
            "unique_both_sides": True,
            "valid_sign": True,
            "no_conflicts": True,
            "case_coverage_verified": True,
            "exact_reference": "exact_source_reference",
            "fallback_evidence": [
                "amount_compatible",
                "merchant_overlap",
                "nearby_date",
            ],
            "installment_evidence": [
                "installment_number_match",
                "installment_amount_relation",
            ],
        },
        "sign_policy": {
            "preserve_source_sign": True,
            "exception_requires": "receipt_or_bank_evidence",
            "unresolved": "pending",
        },
        "date_policy": {
            "installment_one": "verified_purchase_date",
            "later_installments": "purchase_month_first_day_shifted_by_number_minus_one",
            "preserve_statement_close": True,
            "unknown_timestamp_timezone": "pending",
        },
    }


def budget_date(purchase_date: date | None, installment_number: int) -> date:
    """Return the budget date without changing source or statement dates."""
    if purchase_date is None:
        raise ValueError("verified purchase date is required")
    if installment_number < 1:
        raise ValueError("installment number must be positive")
    if installment_number == 1:
        return purchase_date
    month_index = purchase_date.year * 12 + purchase_date.month - 1
    target_index = month_index + installment_number - 1
    return date(target_index // 12, target_index % 12 + 1, 1)
