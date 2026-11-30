from datetime import date

import pytest

from domain.reconciliation_rules import (
    RULES_VERSION,
    MovementEvidence,
    budget_date,
    evaluate_movement,
    rules_document,
)


@pytest.mark.parametrize(
    ("purchase", "number", "expected"),
    [
        (date(2026, 12, 31), 1, date(2026, 12, 31)),
        (date(2026, 12, 31), 2, date(2027, 1, 1)),
        (date(2026, 12, 31), 6, date(2027, 5, 1)),
        (None, 2, None),
    ],
)
def test_budget_date(purchase, number, expected):
    assert budget_date(purchase, number) == expected


def test_budget_date_requires_positive_installment():
    with pytest.raises(ValueError, match="positive"):
        budget_date(date(2026, 1, 1), 0)


@pytest.mark.parametrize(
    ("evidence", "status", "treatment"),
    [
        (MovementEvidence("purchase", -1, True, True, True), "ready", "expense"),
        (MovementEvidence("purchase", 1, True, True, True), "pending", None),
        (
            MovementEvidence("own_transfer", -1, True, True, True),
            "ready",
            "history_only",
        ),
        (MovementEvidence("own_transfer", -1, True, True, False), "pending", None),
        (
            MovementEvidence("statement_payment", -1, True, True, True),
            "ready",
            "history_only",
        ),
        (MovementEvidence("refund", 1, True, True, True), "ready", "refund"),
        (MovementEvidence("adjustment", 1, True, True, True), "pending", None),
        (MovementEvidence("reversal", 1, True, True, True), "pending", None),
        (MovementEvidence("purchase", -1, False, True, True), "pending", None),
        (MovementEvidence("purchase", -1, True, False, True), "pending", None),
    ],
)
def test_movement_decisions(evidence, status, treatment):
    decision = evaluate_movement(evidence)
    assert (decision.status, decision.treatment) == (status, treatment)


def test_rules_document_matches_versioned_consumer_interface():
    document = rules_document()
    assert document["version"] == RULES_VERSION == "1.0"
    assert document["auto_confirmation"]["fallback_evidence"] == [
        "amount_compatible",
        "merchant_overlap",
        "nearby_date",
    ]
