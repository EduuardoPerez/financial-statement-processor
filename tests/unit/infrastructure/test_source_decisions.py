import hashlib
import json
import sqlite3
import stat
from copy import deepcopy
from pathlib import Path

import pytest
from click.testing import CliRunner

from cli.main import cli
from infrastructure.review_journal import ReviewJournal, _canonical
from infrastructure.source_decisions import (
    SourceDecisionJournal,
    migrate_journal,
    record_source_revision,
)


def evidence(*ids):
    return [
        {"id": key, "sha256": hashlib.sha256(key.encode()).hexdigest()} for key in ids
    ]


def revision(decision_id, scope, *, category="Food", **changes):
    ids = scope.get("observation_ids", ["prior-proof"])
    return {
        "decision_id": decision_id,
        "revision_id": decision_id + "-1",
        "supersedes": None,
        "scope": scope,
        "provenance": "owner_confirmed",
        "actor": "synthetic-owner",
        "decided_at": "2025-02-01T12:00:00Z",
        "policy_version": "budget-1",
        "effective_from": "2025-01-01",
        "effective_until": None,
        "evidence": evidence(*ids),
        "action": "set",
        "category": category,
        **changes,
    }


def context(*ids, day="2025-01-12", as_of="2025-03-01T00:00:00Z", **changes):
    return {
        "schema_version": "1.0",
        "as_of": as_of,
        "evidence": evidence(*ids, "prior-proof"),
        "subjects": [
            {
                "observation_id": key,
                "effective_date": day,
                "policy_version": "budget-1",
                "attributes": {"merchant": "Shop", "system": "bbva_visa"},
            }
            for key in ids
        ],
        **changes,
    }


def replay(path, ctx):
    with ReviewJournal(path, read_only=True) as journal:
        return SourceDecisionJournal(journal).export(ctx)


def test_scopes_replay_and_policy_precedence(tmp_path):
    path = tmp_path / "review.sqlite"
    rule = revision(
        "rule", {"kind": "rule", "match": {"merchant": "Shop"}}, category="Rule"
    )
    group = revision(
        "group", {"kind": "finite_set", "observation_ids": ["a", "b"]}, category="Group"
    )
    single = revision(
        "single",
        {"kind": "transaction", "observation_ids": ["a"]},
        category="Individual",
    )
    policy = revision(
        "policy",
        {"kind": "policy", "match": {"system": "bbva_visa"}},
        category="Policy",
    )
    suggestion = revision(
        "suggestion",
        {"kind": "transaction", "observation_ids": ["c"]},
        provenance="suggestion",
        category="Never promoted",
    )
    for item in (rule, group, single, policy, suggestion):
        assert record_source_revision(path, item)
    assert not record_source_revision(path, single)
    ctx = context("a", "b", "c", "d")
    report = replay(path, ctx)
    assert [(x["state"], x["category"]) for x in report["outcomes"]] == [
        ("confirmed", "Individual"),
        ("confirmed", "Group"),
        ("policy_applied", "Rule"),
        ("policy_applied", "Rule"),
    ]
    assert report == replay(path, ctx)
    assert len(report["revisions"]) == 5
    assert (
        report["context_sha256"] == hashlib.sha256(_canonical(ctx).encode()).hexdigest()
    )
    digest = report.pop("payload_sha256")
    assert digest == hashlib.sha256(_canonical(report).encode()).hexdigest()
    # A changed or unavailable explicit subject/evidence blocks weaker policy fallback.
    bad = deepcopy(ctx)
    bad["evidence"][0]["sha256"] = "0" * 64
    assert replay(path, bad)["outcomes"][0]["reason"] == "stale_or_missing_evidence"
    bad = deepcopy(ctx)
    bad["subjects"][0]["policy_version"] = "budget-2"
    assert replay(path, bad)["outcomes"][0]["category"] is None
    no_anchor = context("d", evidence=evidence("d"))
    assert (
        replay(path, no_anchor)["outcomes"][0]["reason"] == "stale_or_missing_evidence"
    )


def test_overrides_cancellation_and_historical_replay(tmp_path):
    path = tmp_path / "review.sqlite"
    first = revision("single", {"kind": "transaction", "observation_ids": ["a"]})
    corrected = {
        **first,
        "revision_id": "single-2",
        "supersedes": "single-1",
        "category": "Health",
        "effective_from": "2025-01-10",
        "decided_at": "2025-02-05T12:00:00Z",
    }
    cancelled = {
        **corrected,
        "revision_id": "single-3",
        "supersedes": "single-2",
        "action": "cancel",
        "category": None,
        "effective_from": "2025-01-15",
        "decided_at": "2025-02-06T12:00:00Z",
    }
    for item in (first, corrected, cancelled):
        assert record_source_revision(path, item)
    assert (
        replay(path, context("a", day="2025-01-09"))["outcomes"][0]["category"]
        == "Food"
    )
    assert (
        replay(path, context("a", day="2025-01-12"))["outcomes"][0]["category"]
        == "Health"
    )
    assert (
        replay(path, context("a", day="2025-01-20"))["outcomes"][0]["reason"]
        == "cancelled_decision"
    )
    assert (
        replay(path, context("a", as_of="2025-02-03T00:00:00Z"))["outcomes"][0][
            "category"
        ]
        == "Food"
    )
    with pytest.raises(ValueError, match="current revision"):
        record_source_revision(path, {**corrected, "revision_id": "fork"})
    with pytest.raises(ValueError, match="Scope cannot change"):
        record_source_revision(
            path,
            {
                **cancelled,
                "revision_id": "broaden",
                "supersedes": "single-3",
                "scope": {"kind": "rule", "match": {"merchant": "Shop"}},
            },
        )
    with pytest.raises(ValueError, match="cannot supersede"):
        record_source_revision(
            path,
            {
                **corrected,
                "revision_id": "infer",
                "supersedes": "single-3",
                "provenance": "inference",
                "decided_at": "2025-02-07T00:00:00Z",
            },
        )
    history = replay(path, context("a"))
    assert len(history["revisions"]) == 3
    assert history["revision_states"] == {
        "single-1": "superseded",
        "single-2": "superseded",
        "single-3": "cancelled",
    }
    conflict = revision("other", first["scope"], category="Other")
    assert record_source_revision(path, conflict)
    assert (
        replay(path, context("a"))["outcomes"][0]["reason"] == "conflicting_decisions"
    )


def test_migrate_legacy_copy_and_restore_without_fabricating_categories(tmp_path):
    source = tmp_path / "legacy.sqlite"
    case = {
        "case_id": "synthetic-case",
        "rules_version": "1.0",
        "alternatives": ["link-1"],
        "links": [
            {
                "link_id": "link-1",
                "evidence_digest": "synthetic",
                "observation_ids": ["a"],
            }
        ],
    }
    with ReviewJournal(source) as journal:
        journal.record(case, "confirm", "link-1")
        original_events = journal.events()
        original_decisions = journal.decisions([case])
    original_bytes = source.read_bytes()
    item = revision("single", {"kind": "transaction", "observation_ids": ["a"]})
    with pytest.raises(ValueError, match="Migrate"):
        record_source_revision(source, item)
    assert source.read_bytes() == original_bytes
    target = tmp_path / "migrated.sqlite"
    migrate_journal(source, target)
    assert source.read_bytes() == original_bytes
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    with ReviewJournal(target, read_only=True) as journal:
        assert journal.events() == original_events
        assert journal.decisions([case]) == original_decisions
        assert journal.connection.execute("PRAGMA user_version").fetchone()[0] == 1
    report = replay(target, context("a"))
    assert report["outcomes"][0]["state"] == "unresolved"
    assert report["legacy_link_events"][0]["category_provenance"] == "unknown_legacy"
    assert record_source_revision(target, item)
    restored = tmp_path / "restored.sqlite"
    migrate_journal(target, restored)
    assert replay(restored, context("a")) == replay(target, context("a"))
    with pytest.raises(FileExistsError):
        migrate_journal(source, restored)
    assert source.read_bytes() == original_bytes
    invalid = tmp_path / "invalid.sqlite"
    with sqlite3.connect(invalid) as conn:
        conn.execute("CREATE TABLE review_events (unknown TEXT)")
    failure = tmp_path / "failed.sqlite"
    with pytest.raises(ValueError, match="Unrecognized"):
        migrate_journal(invalid, failure)
    assert not failure.exists()
    unknown = tmp_path / "unknown.sqlite"
    with sqlite3.connect(unknown) as conn:
        conn.execute("PRAGMA user_version=1")
    unknown_bytes = unknown.read_bytes()
    with pytest.raises(ValueError, match="Unrecognized"):
        record_source_revision(unknown, item)
    assert unknown.read_bytes() == unknown_bytes


def test_cli_source_decisions_and_failed_record(tmp_path: Path):
    path = tmp_path / "review.sqlite"
    input_file = tmp_path / "revision.json"
    input_file.write_text(
        json.dumps(revision("one", {"kind": "transaction", "observation_ids": ["a"]}))
    )
    runner = CliRunner()
    args = ["record-source-decision", str(input_file), "--journal", str(path)]
    first = runner.invoke(cli, args)
    assert first.exit_code == 0, first.output
    retry = runner.invoke(cli, args)
    assert (
        retry.exit_code == 0
        and json.loads(retry.output)["status"] == "already_recorded"
    )
    context_file = tmp_path / "context.json"
    context_file.write_text(json.dumps(context("a", "new")))
    report = runner.invoke(
        cli, ["source-decisions", str(context_file), "--journal", str(path)]
    )
    assert report.exit_code == 0, report.output
    outcomes = json.loads(report.output)["outcomes"]
    assert outcomes[0]["category"] == "Food" and outcomes[1]["category"] is None
    invalid = revision("bad", {"kind": "transaction", "observation_ids": ["a", "b"]})
    input_file.write_text(json.dumps(invalid))
    failure = runner.invoke(cli, args)
    assert failure.exit_code != 0
    assert len(replay(path, context("a"))["revisions"]) == 1
