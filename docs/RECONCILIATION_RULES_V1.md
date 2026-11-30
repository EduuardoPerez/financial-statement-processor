# Reconciliation rules v1.0

`python -m cli.main rules --json` exposes the version and confirmation gates to
the synchronizer. A consumer must leave a proposal pending when it cannot
verify a gate or does not recognize the rules version. This version is a rule
contract, separate from the source package schema version.

## Dates

Keep the original source text and each parsed date role. `purchase` identifies
the purchase date only when the source establishes it. `posted` records a source
posting date. `statement_close` records the card cycle close; it does not replace
the purchase date. Do not convert a source timestamp across time zones without
verified source semantics.

The budget date for installment 1 is the verified purchase date. For
installment *n* ≥ 2, use the first day of the purchase month shifted forward
*n*−1 calendar months. For example, a purchase on 2026-12-27 has budget dates
2026-12-27, 2027-01-01, and 2027-02-01 for installments 1, 2, and 3. Each
charge retains its own statement close, signed amount, and currency. An absent
purchase date or installment number leaves the budget date unresolved.

## Confirmation and exceptions

Automatic confirmation requires one alternative on each side, valid source
signs, no conflicts, and independently verified coverage for the particular
case. An exact source reference may establish the relationship when the other
gates pass. Without one, require compatible amounts, merchant overlap, and a
nearby date. Installments also require an evidenced installment number and an
amount relation between the charge and purchase. A total divided by a count
alone does not prove the installment number. Date and absolute amount alone
never prove identity.

| Case | Treatment |
| --- | --- |
| Purchase | Confirm only with the gates above or a current reviewed decision. Preserve purchase and funding identities separately. |
| Installment charge | Keep its own charge identity, number, amount, currency, and statement cycle. Require installment number and amount relation evidence before automatic confirmation. |
| Own-account transfer | Keep in local history only after ownership and counterpart evidence establish the transfer. A generic transfer description stays pending. |
| Card-statement payment | Keep in local history only after its statement-payment role is established; it is not a new expense. |
| Refund or reversal | Preserve the signed source movement and link to the original only with specific evidence; do not silently net it into a purchase. |
| Adjustment | Keep pending until the adjustment's purpose and direction are established. |
| Missing counterpart | Record coverage and leave pending; incomplete or undeclared coverage cannot establish absence. |

A conflicting Activity sign remains visible. A receipt or bank line can support
an exceptional payment direction, but the original source sign is never
rewritten. Without that evidence the case remains pending. The source package
does not carry an inferred accounting direction.

## Review handoff

The synchronizer emits a versioned result with `cases.bank`,
`cases.operation`, and links with `link_id`, `evidence_digest`,
`observation_ids`, evidence, conflicts, provenance, and review context. The
processor's `review` command records each action in an append-only local JSONL
journal. `review-decisions` emits effective decisions for a synchronizer rerun:

```json
[{"link_id":"link:synthetic","action":"confirm","evidence_digest":"digest","rules_version":"1.0","observation_ids":["bank-synthetic","mp-synthetic"]}]
```

The synchronizer must compare the saved digest, identity, and rules version
against current evidence. Changed evidence returns the case to review. No
review action writes to Google Sheets or assigns an import-row identity.
