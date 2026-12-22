# Local reconciliation review v1

The processor reads the synchronizer's local result JSON (`schema_version:
"1.0"`) and uses its `links` and `cases` to present one case at a time. Run:

```sh
PYTHONPATH=src uv run python -m cli.main review result.json \
  --journal output/review.sqlite --decisions-output output/decisions.json
```

The CLI shows participants, source evidence, conflicts, coverage, alternatives,
source amounts and dates, and the installment and budget-date context. Action
1 selects a counterpart; 2 confirms it; 3 marks it distinct; 4 leaves the case
pending; 5 undoes the latest action; 6 skips without recording an action.
`--revisit` includes decided cases so they can be undone. Repeating the command
resumes from the SQLite journal. Every selected, confirmed, distinct, pending,
and undo action appends an event with the full case snapshot, alternatives,
digest, rules version, and selected link where applicable. Events are never
deleted. Keep the journal and decisions output in a private local directory.

`decisions.json` is an array for the synchronizer's `decisions` argument. Each
current decision contains `link_id`, `action` (`confirm`, `separate`, or
`pending`), `evidence_digest`, `rules_version`, and `observation_ids`. The
processor excludes decisions when link identity, participants, evidence,
conflicts, alternatives, coverage, context, or rules version changes. Matcher
projection fields `status` and `decision` are excluded from the snapshot so a
successful rerun does not invalidate the decision it applied. Prior events
remain available for audit. The CLI reopens changed cases and exports the
previous decision with its original link, evidence digest, rules version, and
observation IDs. This lets the synchronizer mark the changed relationship
`pending_re_review` instead of confirming it automatically. A pending action
is exported but stays in the review queue on the next run. The SQLite journal
is created and retained with owner-only file permissions.

The result's `review_context.budget_date` remains null until a verified purchase
date and installment position are available. The reviewer must inspect the
source dates and month effect before confirming. This workflow writes only
local SQLite and JSON files; it never writes to Sheets.

## Local suggestions

Export active human decisions from the journal without changing it:

```sh
PYTHONPATH=src uv run python -m cli.main review-history \
  --journal output/review.sqlite --result result.json \
  --output output/review-history.json
```

The versioned export contains one active `confirm` or `separate` action per
case, its selected link, and the full evidence snapshot. Undone actions,
pending cases, and repeated events for one case do not increase the precedent
count. Decisions whose cases appear in the current result with changed evidence
or rules are excluded. Older cases absent from that result remain historical
precedents. Keep this export private: snapshots contain financial details.

After the synchronizer creates a suggestion report for the same result, show
it during review:

```sh
PYTHONPATH=src uv run python -m cli.main review result.json \
  --journal output/review.sqlite --decisions-output output/decisions.json \
  --suggestions output/suggestions.json
```

The command accepts suggestion report version `1.1` and rejects earlier reports.
It checks both the result digest and a canonical digest of the journal's
currently effective, exportable `confirm` and `separate` decisions before
displaying suggestions or prompting for actions. A new or undone decision
requires regenerating the history export and suggestion report; events that do
not change the exported decisions leave the report valid. It displays each
suggested action, selected link, and precedent case IDs before the usual
action prompt. A suggestion never selects, confirms, separates, or records a
case automatically; skipping it leaves the journal unchanged.

## Scoped source decisions v1 (PROC-04)

The category decision log is separate from link review actions in the same
owner-private SQLite journal. It is append-only (`source_decision_revisions`),
with local `PRAGMA user_version=1`. Existing link review commands and v1 exports
continue to use `review_events` unchanged. The unversioned journal remains
readable by the old link workflow. Before using scoped decisions with a legacy
journal, migrate to a new path:

```sh
PYTHONPATH=src uv run python -m cli.main migrate-review-journal OLD.sqlite NEW.sqlite
```

Migration uses SQLite backup into a staged owner-only file, verifies the legacy
schema/integrity and history, initializes the new schema transactionally, and
publishes without replacing a destination. Copying v1 also preserves its entire
revision history. The original is retained for rollback. Use a separate copied
journal for validation; an existing checkpoint's journal digest must not be
replaced. No source decision or category is inferred from legacy link actions.

Record an explicit decision revision from a private JSON file:

```sh
PYTHONPATH=src uv run python -m cli.main record-source-decision revision.json \
  --journal NEW.sqlite
```

A fresh journal is created atomically if the path does not exist. The command
rejects an unversioned existing journal rather than migrating in place. The
following is a synthetic owner-confirmed transaction scope (the digest is an
illustrative placeholder):

```json
{
  "decision_id": "decision-synthetic", "revision_id": "revision-1",
  "supersedes": null, "action": "set", "category": "Example",
  "provenance": "owner_confirmed", "actor": "synthetic-owner",
  "decided_at": "2025-02-01T12:00:00Z", "policy_version": "budget-v1",
  "effective_from": "2025-01-01", "effective_until": null,
  "scope": {"kind": "transaction", "observation_ids": ["obs-synthetic"]},
  "evidence": [{"id": "obs-synthetic", "sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}]
}
```

`decision_id` identifies a decision chain; `revision_id` is globally unique.
A later revision must name the current revision in `supersedes`, cannot change
scope, must preserve nondecreasing offset-aware decision time, and cannot
replace owner-confirmed provenance with an inference. Retrying the identical
revision is idempotent; a conflicting ID or fork is rejected. `action: cancel`
requires an explicit owner revision, `category: null`, and its own effective
interval. The original remains immutable. Scope kinds are:

- `transaction`: exactly one observation ID; `finite_set`: an explicit nonempty
  set of observation IDs. Each confirmed ID needs a pinned evidence digest.
- `rule`: nonempty exact `match` predicates including `merchant` or `item`;
  `policy`: nonempty explicit `match` predicates. Supported attributes are
  `system`, `merchant`, `item`, `instrument`, `currency`. No substring or
  fuzzy matching, and no automatic generalization of finite scopes. Confirmed
  reusable scopes need pinned historical evidence. Store canonical, reviewed
  attributes from the relevant source or receipt when available.
- `unknown`: only `unknown_legacy` provenance. An unknown legacy scope is never
  applied to a subject. `suggestion`, `inference`, and `unknown_legacy` are
  preserved independently of `owner_confirmed`; they never create an approved
  category. Unknown historical time, actor, effective start and policy may be
  null for these unconfirmed revisions. A confirmed decision requires all four.

Effective dates are inclusive ISO dates and separate from `decided_at`.
Corrections/cancellations apply only over their effective interval; the prior
applicable revision remains available outside it. Independent conflicting
same-priority decisions remain unresolved. Transaction overrides precede
finite-set overrides, then explicit reusable rules, then policies. A stale or
cancelled higher-priority owner decision blocks weaker automatic fallback for
that subject. The processor does not normalize category names or change budget
policies; SYNC-05 owns the actual accounting application and validation.

Export the private versioned replay artifact without mutating the journal:

```sh
PYTHONPATH=src uv run python -m cli.main source-decisions context.json \
  --journal NEW.sqlite > source-decisions.json
```

`context.json` has `schema_version: "1.0"`, offset-aware `as_of`, an `evidence`
array of `{id, sha256}`, and `subjects` containing unique `observation_id`,
`effective_date`, `policy_version`, and exact `attributes` (from the supported
scope fields). The caller must construct the context from validated current
source/receipt artifacts and the referenced historical evidence available at
`as_of`; retain the original digests, never fabricate missing references.
A subject needs its own current evidence even when applying a reusable rule.
If pinned evidence is absent or a digest/policy differs, the matching decision
is unresolved. The replay does not transfer a transaction decision to a revised
observation ID. A newly matched policy outcome is distinct from a human label.

The output has `schema_version: "1.0"`, `artifact_kind: "source_decisions"`,
`owner: "processor"`, `as_of`, `context_sha256`, full `revisions`,
`revision_states` (lineage state at as_of), `outcomes` per subject, and
`legacy_link_events` with original event identity, fingerprint and raw recorded
time, explicitly marked `category_provenance: "unknown_legacy"`. Full history is
retained for audit, including revisions later than `as_of`; it must not be used
as a category feature for historical replay. A superseded revision can still
apply outside the successor's effective interval. Only the as-of scoped
`outcomes` are eligible for current policy application. Outcomes provide
`observation_id`, `state` (`confirmed`, `policy_applied`, `unresolved`),
`category` (null for unresolved), `revision_ids`, and explicit reason.
`payload_sha256` is SHA-256 of canonical sorted compact UTF-8 JSON excluding
itself; `context_sha256` pins the complete canonical context. SYNC-05 must
validate both digests/version/owner and rerun replay if source evidence, policy,
context or revision history changes. It must not treat `policy_applied` as a
confirmed category-training label, nor use unknown or future evidence.
No new preview or financial write is authorized by this artifact.
