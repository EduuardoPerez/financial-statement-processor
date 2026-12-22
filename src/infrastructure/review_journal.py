"""Append-only local review journal for versioned reconciliation results."""

import hashlib
import json
import os
import sqlite3
from pathlib import Path
from typing import Any


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def review_cases(result: dict[str, Any]) -> list[dict[str, Any]]:
    """Build review snapshots from the synchronizer's versioned result."""
    if result.get("schema_version") != "1.0":
        raise ValueError("unsupported schema_version")
    if not result.get("rules_version") or not isinstance(result.get("links"), list):
        raise ValueError("missing rules_version or links")
    links = {link["link_id"]: link for link in result["links"]}
    if len(links) != len(result["links"]):
        raise ValueError("duplicate link_id")
    cases: list[dict[str, Any]] = []
    covered_links: set[str] = set()
    for side in ("bank", "operation"):
        for case in result.get("cases", {}).get(side, []):
            alternatives = sorted(set(case["alternatives"]))
            if any(link_id not in links for link_id in alternatives):
                raise ValueError("case references unknown link")
            if side == "operation" and set(alternatives) <= covered_links:
                continue
            cases.append(
                {
                    "case_id": f"{side}:{case['subject_id']}",
                    "rules_version": result["rules_version"],
                    "alternatives": alternatives,
                    "links": [
                        {
                            k: v
                            for k, v in links[link_id].items()
                            if k not in {"status", "decision"}
                        }
                        for link_id in alternatives
                        if link_id in links
                    ],
                }
            )
            covered_links.update(alternatives)
    for link_id in sorted(links.keys() - covered_links):
        cases.append(
            {
                "case_id": f"link:{link_id}",
                "rules_version": result["rules_version"],
                "alternatives": [link_id],
                "links": [
                    {
                        k: v
                        for k, v in links[link_id].items()
                        if k not in {"status", "decision"}
                    }
                ],
            }
        )
    return cases


class ReviewJournal:
    """Persist every action and reconstruct current decisions from event history."""

    def __init__(self, path: Path, *, read_only: bool = False):
        if read_only:
            self.connection = sqlite3.connect(
                path.resolve().as_uri() + "?mode=ro", uri=True
            )
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            try:
                os.fchmod(descriptor, 0o600)
            finally:
                os.close(descriptor)
            self.connection = sqlite3.connect(path)
        self.connection.row_factory = sqlite3.Row
        if self.connection.execute("PRAGMA user_version").fetchone()[0] not in (0, 1):
            self.connection.close()
            raise ValueError("Unsupported review journal version")
        if not read_only:
            self.connection.execute(
                """CREATE TABLE IF NOT EXISTS review_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                case_id TEXT NOT NULL,
                action TEXT NOT NULL,
                link_id TEXT,
                fingerprint TEXT NOT NULL,
                snapshot_json TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )"""
            )
            self.connection.commit()

    def __enter__(self) -> ReviewJournal:
        return self

    def __exit__(self, *_args: object) -> None:
        self.connection.close()

    def events(self) -> list[dict[str, Any]]:
        rows = self.connection.execute("SELECT * FROM review_events ORDER BY event_id")
        return [dict(row) for row in rows]

    def record(
        self, case: dict[str, Any], action: str, link_id: str | None = None
    ) -> None:
        if action not in {"select", "confirm", "separate", "pending", "undo"}:
            raise ValueError(f"unsupported review action: {action}")
        if (
            action in {"select", "confirm", "separate"}
            and link_id not in case["alternatives"]
        ):
            raise ValueError("selected link is not a case alternative")
        if action in {"pending", "undo"} and link_id is not None:
            raise ValueError(f"{action} does not accept a link")
        snapshot = _canonical(case)
        fingerprint = hashlib.sha256(snapshot.encode("utf-8")).hexdigest()
        with self.connection:
            self.connection.execute(
                """INSERT INTO review_events
                (case_id, action, link_id, fingerprint, snapshot_json)
                VALUES (?, ?, ?, ?, ?)""",
                (case["case_id"], action, link_id, fingerprint, snapshot),
            )

    def _current_events(self) -> dict[str, dict[str, Any]]:
        history: dict[str, list[dict[str, Any]]] = {}
        for event in self.events():
            stack = history.setdefault(event["case_id"], [])
            if event["action"] == "undo":
                if stack:
                    stack.pop()
            else:
                stack.append(event)
        return {case_id: stack[-1] for case_id, stack in history.items() if stack}

    def export_history(
        self, current_cases: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        """Export one active human decision per case with its review evidence."""
        cases = []
        current = {case["case_id"]: case for case in current_cases or []}
        for case_id, event in sorted(self._current_events().items()):
            if event["action"] not in {"confirm", "separate"}:
                continue
            if case_id in current:
                fingerprint = hashlib.sha256(
                    _canonical(current[case_id]).encode("utf-8")
                ).hexdigest()
                if event["fingerprint"] != fingerprint:
                    continue
            cases.append(
                {
                    "case_id": case_id,
                    "action": event["action"],
                    "link_id": event["link_id"],
                    "snapshot": json.loads(event["snapshot_json"]),
                }
            )
        return {"schema_version": "1.0", "cases": cases}

    def current_action(self, case: dict[str, Any]) -> tuple[str, str | None] | None:
        """Return the resumed action only if this exact case snapshot still applies."""
        event = self._current_events().get(case["case_id"])
        if event is None:
            return None
        fingerprint = hashlib.sha256(_canonical(case).encode("utf-8")).hexdigest()
        if event["fingerprint"] != fingerprint:
            return None
        return event["action"], event["link_id"]

    def decisions(self, cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Return only current, fully matching decisions for matcher reruns."""
        output: list[dict[str, Any]] = []
        current = self._current_events()
        for case in cases:
            event = current.get(case["case_id"])
            if event is None:
                continue
            fingerprint = hashlib.sha256(_canonical(case).encode("utf-8")).hexdigest()
            if event["fingerprint"] != fingerprint:
                continue
            if event["action"] not in {"confirm", "separate", "pending"}:
                continue
            selected = event["link_id"]
            if selected is None:
                selected = (
                    case["alternatives"][0] if len(case["alternatives"]) == 1 else None
                )
            link = next(
                (item for item in case["links"] if item["link_id"] == selected), None
            )
            if link is None:
                continue
            output.append(
                {
                    "link_id": selected,
                    "action": event["action"],
                    "evidence_digest": link["evidence_digest"],
                    "rules_version": case["rules_version"],
                    "observation_ids": link["observation_ids"],
                }
            )
        return output

    def export_decisions(self, cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Include prior decisions so changed cases stay pending in the matcher."""
        visible_observations = {
            observation_id
            for case in cases
            for link in case["links"]
            for observation_id in link["observation_ids"]
        }
        by_link: dict[str, dict[str, Any]] = {}
        for event in sorted(
            self._current_events().values(), key=lambda item: item["event_id"]
        ):
            if event["action"] not in {"confirm", "separate", "pending"}:
                continue
            snapshot = json.loads(event["snapshot_json"])
            selected = event["link_id"]
            for link in snapshot["links"]:
                if selected is not None and link["link_id"] != selected:
                    continue
                if not visible_observations.intersection(link["observation_ids"]):
                    continue
                by_link[link["link_id"]] = {
                    "link_id": link["link_id"],
                    "action": event["action"],
                    "evidence_digest": link["evidence_digest"],
                    "rules_version": snapshot["rules_version"],
                    "observation_ids": link["observation_ids"],
                }
        return [by_link[link_id] for link_id in sorted(by_link)]
