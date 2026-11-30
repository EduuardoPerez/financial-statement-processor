# Reconciliation rules v1

The rule contract has `version: "1.0"`, independent of the source package's
`schema_version: "1.0"`. `PYTHONPATH=src uv run python -m cli.main rules --json`
prints the machine-readable automatic-confirmation gate consumed by the
synchronizer. Changing a rule requires a new rules version and review of prior
decisions.

The JSON also publishes `date_policy`: installment one uses the verified
purchase date, later installments use the first day of the purchase month
shifted by the installment number minus one, the statement close remains a
separate source value, and an unknown timestamp timezone stays pending.

`domain.reconciliation_rules.budget_date(verified_purchase_date,
installment_number)` returns a date or `None`. Installment 1 uses the verified
purchase date. Installment *n* uses day 1 of the purchase month shifted by
*n*−1 calendar months. A missing or unverified purchase date must be passed as
`None`; the function never substitutes a posting date or statement close.
The source purchase date, posting date, statement close, amount, currency, and
raw timestamp remain separate values. Timestamp zones are not converted until
their source meaning is verified.

`evaluate_movement(MovementEvidence)` returns `MovementDecision` with `status`,
optional `treatment`, and machine-readable `reasons`. Identity, coverage, and
counterpart flags must derive from source evidence; matching date and amount
alone cannot set them. A source sign is `-1` for outflow and `1` for inflow.

| Kind | Expected sign | Treatment when all evidence is verified | Otherwise |
| --- | --- | --- | --- |
| Purchase, including an installment charge | Outflow | Expense | Pending |
| Own-account transfer | Outflow | Local history only | Pending until ownership and counterpart are verified |
| Card statement payment | Outflow | Local history only | Pending until payment purpose and counterpart are verified |
| Refund | Inflow | Refund, linked to its evidenced original movement | Pending |
| Adjustment | Source-dependent | None | Pending for review |
| Reversal | Source-dependent | None | Pending for review |

An unexpected source sign always stays pending, even when another source
suggests a purchase. Keep both the raw sign and the conflicting evidence visible
to review. Insufficient coverage, uncertain identity, and missing counterpart
also stay pending. This table classifies evidence only; it does not create a
purchase identity or a Sheets import row.

Automatic relationship confirmation requires unique alternatives on both
sides, verified coverage, compatible opposite source signs, no conflicts, and
either an exact source reference or compatible amount plus merchant overlap
and nearby date. Installments additionally need matching installment number
and amount relation. The synchronizer applies this gate to its candidate
links; a candidate is not a confirmed purchase.
