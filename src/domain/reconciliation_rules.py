"""Pure, versioned rules for interpreting reviewed reconciliation evidence."""

from dataclasses import dataclass
from datetime import date
from typing import Literal

RULES_VERSION = "1.0"
MovementKind = Literal[
    "purchase", "own_transfer", "statement_payment", "refund", "adjustment", "reversal"
]
Treatment = Literal["expense", "history_only", "refund"]


@dataclass(frozen=True)
class MovementEvidence:
    kind: MovementKind
    source_sign: int
    identity_verified: bool
    coverage_verified: bool
    counterpart_verified: bool


@dataclass(frozen=True)
class MovementDecision:
    status: Literal["ready", "pending"]
    treatment: Treatment | None
    reasons: tuple[str, ...]


def budget_date(purchase_date: date | None, installment_number: int) -> date | None:
    """Return the budget date only from a verified purchase date."""
    if installment_number < 1:
        raise ValueError("installment_number must be positive")
    if purchase_date is None:
        return None
    if installment_number == 1:
        return purchase_date
    month_index = purchase_date.year * 12 + purchase_date.month - 1
    shifted = month_index + installment_number - 1
    return date(shifted // 12, shifted % 12 + 1, 1)


def evaluate_movement(evidence: MovementEvidence) -> MovementDecision:
    """Classify source evidence without inferring identity from date and amount."""
    reasons: list[str] = []
    if not evidence.identity_verified:
        reasons.append("identity_unverified")
    if not evidence.coverage_verified:
        reasons.append("coverage_unverified")
    if not evidence.counterpart_verified:
        reasons.append("counterpart_unverified")
    if evidence.source_sign not in (-1, 1):
        reasons.append("invalid_sign")
    elif evidence.kind in ("purchase", "own_transfer", "statement_payment"):
        if evidence.source_sign != -1:
            reasons.append("unexpected_sign")
    elif evidence.kind == "refund" and evidence.source_sign != 1:
        reasons.append("unexpected_sign")
    if evidence.kind in ("adjustment", "reversal"):
        reasons.append("requires_review")
    if reasons:
        return MovementDecision("pending", None, tuple(reasons))
    treatment: Treatment = (
        "expense"
        if evidence.kind == "purchase"
        else "refund"
        if evidence.kind == "refund"
        else "history_only"
    )
    return MovementDecision("ready", treatment, ())


def rules_document() -> dict[str, object]:
    """Describe the exact automatic confirmation gate consumed by the matcher."""
    return {
        "version": RULES_VERSION,
        "date_policy": {
            "installment_one": "verified_purchase_date",
            "later_installments": "purchase_month_first_day_shifted_by_number_minus_one",
            "preserve_statement_close": True,
            "unknown_timestamp_timezone": "pending",
        },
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
    }
