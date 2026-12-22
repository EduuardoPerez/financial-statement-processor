"""Versioned, append-only source decisions in the processor review journal."""

import hashlib
import json
import os
import re
import sqlite3
import tempfile
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import Any

from .review_journal import ReviewJournal, _canonical

SCHEMA_VERSION = 1
LEGACY_COLUMNS = [
    ("event_id", "INTEGER", 0, None, 1),
    ("case_id", "TEXT", 1, None, 0),
    ("action", "TEXT", 1, None, 0),
    ("link_id", "TEXT", 0, None, 0),
    ("fingerprint", "TEXT", 1, None, 0),
    ("snapshot_json", "TEXT", 1, None, 0),
    ("created_at", "TEXT", 1, "CURRENT_TIMESTAMP", 0),
]
PROVENANCE = {"owner_confirmed", "suggestion", "inference", "unknown_legacy"}
ATTRIBUTES = {"system", "merchant", "item", "instrument", "currency"}
PRIORITY = {"transaction": 0, "finite_set": 1, "rule": 2, "policy": 3}


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"Invalid {field}")
    return value


def _timestamp(value: Any) -> datetime:
    parsed = datetime.fromisoformat(_text(value, "timestamp"))
    if parsed.utcoffset() is None:
        raise ValueError("Timestamp requires a timezone offset")
    return parsed


def _date(value: Any) -> date:
    return date.fromisoformat(_text(value, "effective date"))


def _digest(value: Any) -> str:
    digest = _text(value, "evidence digest")
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Evidence digest must be SHA-256 hex")
    return digest


def _evidence(items: Any) -> dict[str, str]:
    if not isinstance(items, list):
        raise ValueError("Evidence must be an array")
    result = {}
    for item in items:
        key = _text(item["id"], "evidence ID")
        if key in result:
            raise ValueError("Duplicate evidence ID")
        result[key] = _digest(item["sha256"])
    return result


def _validate_revision(revision: dict[str, Any]) -> None:
    for field in ("decision_id", "revision_id"):
        _text(revision[field], field)
    if revision["supersedes"] is not None:
        _text(revision["supersedes"], "supersedes")
    provenance = revision["provenance"]
    if provenance not in PROVENANCE or revision["action"] not in {"set", "cancel"}:
        raise ValueError("Invalid provenance or action")
    if provenance == "owner_confirmed":
        _text(revision["actor"], "owner provenance")
        _timestamp(revision["decided_at"])
        _text(revision["policy_version"], "policy version")
    else:
        if revision["actor"] is not None:
            _text(revision["actor"], "actor")
        if revision["decided_at"] is not None:
            _timestamp(revision["decided_at"])
        if revision["policy_version"] is not None:
            _text(revision["policy_version"], "policy version")
    if revision["action"] == "set":
        _text(revision["category"], "category")
    elif revision["category"] is not None or provenance != "owner_confirmed":
        raise ValueError(
            "Cancellation requires explicit owner provenance and no category"
        )
    start = revision["effective_from"]
    end = revision["effective_until"]
    if start is not None:
        _date(start)
    elif provenance == "owner_confirmed":
        raise ValueError("Confirmed decision needs an effective start")
    if end is not None and (start is None or _date(end) < _date(start)):
        raise ValueError("Invalid effective interval")
    evidence = _evidence(revision["evidence"])
    scope = revision["scope"]
    kind = scope["kind"]
    if kind in {"transaction", "finite_set"}:
        ids = scope["observation_ids"]
        if (
            not isinstance(ids, list)
            or not ids
            or set(scope) != {"kind", "observation_ids"}
        ):
            raise ValueError("Invalid explicit observation scope")
        for item in ids:
            _text(item, "observation ID")
        if len(set(ids)) != len(ids) or (kind == "transaction" and len(ids) != 1):
            raise ValueError("Invalid observation scope cardinality")
        if provenance == "owner_confirmed" and not set(ids) <= evidence.keys():
            raise ValueError("Explicit scope needs evidence for every observation")
    elif kind in {"rule", "policy"}:
        match = scope["match"]
        if (
            set(scope) != {"kind", "match"}
            or not isinstance(match, dict)
            or not match
            or not match.keys() <= ATTRIBUTES
        ):
            raise ValueError("Reusable scope needs explicit supported predicates")
        for value in match.values():
            _text(value, "scope predicate")
        if kind == "rule" and not {"merchant", "item"}.intersection(match):
            raise ValueError("Rule requires a merchant or item predicate")
        if provenance == "owner_confirmed" and not evidence:
            raise ValueError("Confirmed reusable scope needs evidence")
    elif kind != "unknown" or provenance != "unknown_legacy" or set(scope) != {"kind"}:
        raise ValueError("Unknown scope cannot be confirmed")


def _version(connection: sqlite3.Connection) -> int:
    return int(connection.execute("PRAGMA user_version").fetchone()[0])


def _check_legacy_schema(connection: sqlite3.Connection) -> None:
    columns = [
        tuple(row)[1:] for row in connection.execute("PRAGMA table_info(review_events)")
    ]
    if columns != LEGACY_COLUMNS:
        raise ValueError("Unrecognized review journal schema")
    if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise ValueError("Review journal integrity check failed")


def _check_v1_schema(connection: sqlite3.Connection) -> None:
    _check_legacy_schema(connection)
    columns = [
        tuple(row)[1:]
        for row in connection.execute("PRAGMA table_info(source_decision_revisions)")
    ]
    if columns != [
        ("sequence", "INTEGER", 0, None, 1),
        ("revision_id", "TEXT", 1, None, 0),
        ("decision_id", "TEXT", 1, None, 0),
        ("supersedes", "TEXT", 0, None, 0),
        ("payload", "TEXT", 1, None, 0),
    ]:
        raise ValueError("Unrecognized source decision schema")


def _initialize(connection: sqlite3.Connection) -> None:
    _check_legacy_schema(connection)
    if _version(connection) != 0:
        raise ValueError("Expected unversioned legacy review journal")
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("""CREATE TABLE source_decision_revisions (
            sequence INTEGER PRIMARY KEY AUTOINCREMENT,
            revision_id TEXT NOT NULL UNIQUE,
            decision_id TEXT NOT NULL,
            supersedes TEXT REFERENCES source_decision_revisions(revision_id),
            payload TEXT NOT NULL
        )""")
        connection.execute(
            "CREATE INDEX source_decision_chain ON source_decision_revisions(decision_id, sequence)"
        )
        connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")


def migrate_journal(source: Path, destination: Path) -> None:
    """Copy a legacy or v1 journal to a new validated, owner-only path."""
    if destination.exists() or destination.is_symlink():
        raise FileExistsError("Migration destination already exists")
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=destination.parent)
    os.close(descriptor)
    staging = Path(temporary)
    try:
        with ReviewJournal(source, read_only=True) as original:
            _check_legacy_schema(original.connection)
            version = _version(original.connection)
            if version not in (0, SCHEMA_VERSION):
                raise ValueError("Unsupported review journal version")
            if version == SCHEMA_VERSION:
                _check_v1_schema(original.connection)
            copy = sqlite3.connect(staging)
            try:
                original.connection.backup(copy)
                original_events = original.events()
                if version == 0:
                    _initialize(copy)
                _check_legacy_schema(copy)
                if copy.execute("PRAGMA foreign_key_check").fetchall():
                    raise ValueError("Migrated journal has invalid references")
                copy.row_factory = sqlite3.Row
                if [
                    dict(row)
                    for row in copy.execute(
                        "SELECT * FROM review_events ORDER BY event_id"
                    )
                ] != original_events:
                    raise ValueError("Migrated history differs")
                if version == SCHEMA_VERSION and [
                    tuple(row)
                    for row in copy.execute(
                        "SELECT * FROM source_decision_revisions ORDER BY sequence"
                    )
                ] != [
                    tuple(row)
                    for row in original.connection.execute(
                        "SELECT * FROM source_decision_revisions ORDER BY sequence"
                    )
                ]:
                    raise ValueError("Migrated decision revisions differ")
            finally:
                copy.close()
        # A same-directory hard link publishes the completed copy without replacing
        # an existing destination, even if another migration won the race.
        os.link(staging, destination)
    finally:
        staging.unlink(missing_ok=True)


def record_source_revision(path: Path, revision: dict[str, Any]) -> bool:
    """Record in a v1 journal or publish a new journal without replacing one."""
    _validate_revision(revision)
    if path.exists():
        with ReviewJournal(path, read_only=True) as existing:
            SourceDecisionJournal(existing)
        with ReviewJournal(path) as store:
            return SourceDecisionJournal(store).record(revision)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent)
    os.close(descriptor)
    staging = Path(temporary)
    try:
        with ReviewJournal(staging) as store:
            recorded = SourceDecisionJournal(store, initialize=True).record(revision)
        os.link(staging, path)
        return recorded
    finally:
        staging.unlink(missing_ok=True)


class SourceDecisionJournal:
    """Use the existing journal with a separate versioned source-decision table."""

    def __init__(self, journal: ReviewJournal, *, initialize: bool = False):
        self.connection = journal.connection
        if initialize:
            _initialize(self.connection)
        if _version(self.connection) != SCHEMA_VERSION:
            raise ValueError("Migrate the legacy journal to a separate v1 copy first")
        _check_v1_schema(self.connection)
        self.connection.execute("PRAGMA foreign_keys=ON")

    def revisions(self) -> list[dict[str, Any]]:
        return [
            json.loads(row[0])
            for row in self.connection.execute(
                "SELECT payload FROM source_decision_revisions ORDER BY sequence"
            )
        ]

    def record(self, revision: dict[str, Any]) -> bool:
        _validate_revision(revision)
        payload = _canonical(revision)
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            existing = self.connection.execute(
                "SELECT payload FROM source_decision_revisions WHERE revision_id=?",
                (revision["revision_id"],),
            ).fetchone()
            if existing:
                if existing[0] != payload:
                    raise ValueError("Revision ID already has different content")
                return False
            previous = self.connection.execute(
                "SELECT payload FROM source_decision_revisions WHERE decision_id=? ORDER BY sequence DESC LIMIT 1",
                (revision["decision_id"],),
            ).fetchone()
            if previous:
                old = json.loads(previous[0])
                if revision["supersedes"] != old["revision_id"]:
                    raise ValueError("Revision must supersede current revision")
                if revision["scope"] != old["scope"]:
                    raise ValueError("Scope cannot change within a decision chain")
                if (
                    old["provenance"] == "owner_confirmed"
                    and revision["provenance"] != "owner_confirmed"
                ):
                    raise ValueError(
                        "Unconfirmed input cannot supersede owner decision"
                    )
                if old["decided_at"] and (
                    not revision["decided_at"]
                    or _timestamp(revision["decided_at"])
                    < _timestamp(old["decided_at"])
                ):
                    raise ValueError("Decision time precedes prior revision")
            elif revision["supersedes"] is not None or revision["action"] == "cancel":
                raise ValueError(
                    "Initial revision cannot supersede or cancel another revision"
                )
            self.connection.execute(
                "INSERT INTO source_decision_revisions (revision_id, decision_id, supersedes, payload) VALUES (?, ?, ?, ?)",
                (
                    revision["revision_id"],
                    revision["decision_id"],
                    revision["supersedes"],
                    payload,
                ),
            )
        return True

    def export(self, context: dict[str, Any]) -> dict[str, Any]:
        if context["schema_version"] != "1.0":
            raise ValueError("Unsupported replay context version")
        as_of = _timestamp(context["as_of"])
        evidence = _evidence(context["evidence"])
        with self.connection:
            self.connection.execute("BEGIN")
            revisions = self.revisions()
            legacy_rows = list(
                self.connection.execute("SELECT * FROM review_events ORDER BY event_id")
            )
        chains: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for item in revisions:
            chains[item["decision_id"]].append(item)
        outcomes = []
        seen = set()
        if not isinstance(context["subjects"], list):
            raise ValueError("Replay subjects must be an array")
        for subject in context["subjects"]:
            observation_id = _text(subject["observation_id"], "observation ID")
            if observation_id in seen:
                raise ValueError("Duplicate replay subject")
            seen.add(observation_id)
            day = _date(subject["effective_date"])
            _text(subject["policy_version"], "subject policy version")
            attrs = subject["attributes"]
            if not isinstance(attrs, dict) or not attrs.keys() <= ATTRIBUTES:
                raise ValueError("Invalid replay attributes")
            for value in attrs.values():
                _text(value, "replay attribute")
            eligible = []
            for chain in chains.values():
                # A correction may apply to a narrower effective period. Keep the
                # applicable historical revision outside that interval.
                for revision in reversed(chain):
                    scope = revision["scope"]
                    kind = scope["kind"]
                    if (
                        kind not in PRIORITY
                        or revision["decided_at"] is None
                        or _timestamp(revision["decided_at"]) > as_of
                    ):
                        continue
                    if (
                        revision["effective_from"] is None
                        or not _date(revision["effective_from"]) <= day
                    ):
                        continue
                    if revision["effective_until"] and day > _date(
                        revision["effective_until"]
                    ):
                        continue
                    matches = (
                        observation_id in scope["observation_ids"]
                        if kind in {"transaction", "finite_set"}
                        else all(attrs.get(k) == v for k, v in scope["match"].items())
                    )
                    if matches:
                        eligible.append(revision)
                        break
            confirmed = [
                item for item in eligible if item["provenance"] == "owner_confirmed"
            ]
            outcome: dict[str, Any] = {
                "observation_id": observation_id,
                "state": "unresolved",
                "category": None,
                "revision_ids": sorted(item["revision_id"] for item in eligible),
                "reason": "no_confirmed_decision",
            }
            if confirmed:
                rank = min(PRIORITY[item["scope"]["kind"]] for item in confirmed)
                best = [
                    item
                    for item in confirmed
                    if PRIORITY[item["scope"]["kind"]] == rank
                ]
                outcome["revision_ids"] = sorted(item["revision_id"] for item in best)
                if any(item["action"] == "cancel" for item in best):
                    outcome["reason"] = "cancelled_decision"
                elif observation_id not in evidence or any(
                    item["policy_version"] != subject["policy_version"]
                    or any(
                        evidence.get(key) != digest
                        for key, digest in _evidence(item["evidence"]).items()
                    )
                    for item in best
                ):
                    outcome["reason"] = "stale_or_missing_evidence"
                elif len({item["category"] for item in best}) != 1:
                    outcome["reason"] = "conflicting_decisions"
                else:
                    outcome.update(
                        state="confirmed" if rank <= 1 else "policy_applied",
                        category=best[0]["category"],
                        reason="scoped_decision",
                    )
            outcomes.append(outcome)
        legacy = [
            {
                "event_id": row["event_id"],
                "case_id": row["case_id"],
                "action": row["action"],
                "fingerprint": row["fingerprint"],
                "created_at_raw": row["created_at"],
                "category_provenance": "unknown_legacy",
            }
            for row in legacy_rows
        ]
        revision_states = {}
        for chain in chains.values():
            visible = [
                item
                for item in chain
                if item["decided_at"] is not None
                and _timestamp(item["decided_at"]) <= as_of
            ]
            for item in chain:
                state = "unresolved"
                if item in visible:
                    if item is not visible[-1]:
                        state = "superseded"
                    elif item["action"] == "cancel":
                        state = "cancelled"
                    elif item["provenance"] == "owner_confirmed":
                        state = "confirmed"
                    elif item["provenance"] in {"suggestion", "inference"}:
                        state = "inferred"
                revision_states[item["revision_id"]] = state
        artifact = {
            "schema_version": "1.0",
            "artifact_kind": "source_decisions",
            "owner": "processor",
            "as_of": context["as_of"],
            "context_sha256": hashlib.sha256(_canonical(context).encode()).hexdigest(),
            "revisions": revisions,
            "revision_states": revision_states,
            "outcomes": sorted(outcomes, key=lambda item: item["observation_id"]),
            "legacy_link_events": legacy,
        }
        return {
            **artifact,
            "payload_sha256": hashlib.sha256(_canonical(artifact).encode()).hexdigest(),
        }
