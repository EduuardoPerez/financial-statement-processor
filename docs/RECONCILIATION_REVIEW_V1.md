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
