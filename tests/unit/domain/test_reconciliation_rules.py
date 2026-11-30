from datetime import date

import pytest

from domain.reconciliation_rules import budget_date, rules_document


def test_rules_document_versions_confirmation_gates() -> None:
    rules = rules_document()
    assert rules["version"] == "1.0"
    gate = rules["auto_confirmation"]
    assert gate["unique_both_sides"] is True
    assert gate["valid_sign"] is True
    assert gate["no_conflicts"] is True
    assert gate["case_coverage_verified"] is True
    assert gate["fallback_evidence"] == [
        "amount_compatible",
        "merchant_overlap",
        "nearby_date",
    ]
    assert gate["installment_evidence"] == [
        "installment_number_match",
        "installment_amount_relation",
    ]
    assert rules["sign_policy"] == {
        "preserve_source_sign": True,
        "exception_requires": "receipt_or_bank_evidence",
        "unresolved": "pending",
    }
    assert rules["date_policy"]["unknown_timestamp_timezone"] == "pending"


def test_budget_date_preserves_purchase_date_for_first_installment() -> None:
    assert budget_date(date(2026, 12, 27), 1) == date(2026, 12, 27)


def test_budget_date_rolls_to_first_day_across_year_boundary() -> None:
    assert budget_date(date(2026, 12, 27), 3) == date(2027, 2, 1)


def test_budget_date_requires_verified_purchase_date_and_positive_installment() -> None:
    with pytest.raises(ValueError, match="purchase date"):
        budget_date(None, 2)
    with pytest.raises(ValueError, match="installment"):
        budget_date(date(2026, 1, 1), 0)
