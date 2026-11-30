"""Append-only local journal for human reconciliation review actions."""

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ACTION_NAMES = {"select", "confirm", "separate", "pending", "undo"}


def read_review_events(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    events: list[dict[str, Any]] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        try:
            event = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"review journal line {number}: invalid JSON") from exc
        if not isinstance(event, dict) or event.get("action") not in ACTION_NAMES:
            raise ValueError(f"review journal line {number}: invalid action")
        if not isinstance(event.get("link"), dict) or not isinstance(
            event.get("rules_version"), str
        ):
            raise ValueError(f"review journal line {number}: incomplete context")
        events.append(event)
    return events


def read_review_decisions(path: Path) -> list[dict[str, Any]]:
    """Replay the journal, retaining the evidence at the latest effective action."""
    stacks: dict[str, list[dict[str, Any]]] = {}
    for event in read_review_events(path):
        link = event["link"]
        link_id = link["link_id"]
        stack = stacks.setdefault(link_id, [])
        if event["action"] == "undo":
            if stack:
                stack.pop()
        else:
            stack.append(event)
    latest_by_observations: dict[tuple[str, ...], dict[str, Any]] = {}
    for stack in stacks.values():
        if not stack:
            continue
        event = stack[-1]
        link = event["link"]
        identity = tuple(sorted(link["observation_ids"]))
        previous = latest_by_observations.get(identity)
        if previous is None or event["sequence"] > previous["sequence"]:
            latest_by_observations[identity] = event
    return [
        {
            "link_id": event["link"]["link_id"],
            "action": "pending" if event["action"] == "select" else event["action"],
            "evidence_digest": event["link"]["evidence_digest"],
            "rules_version": event["rules_version"],
            "observation_ids": event["link"]["observation_ids"],
        }
        for event in sorted(
            latest_by_observations.values(), key=lambda item: item["link"]["link_id"]
        )
    ]


def append_review_action(
    path: Path,
    result: dict[str, Any],
    case_id: str,
    link_id: str,
    action: str,
) -> dict[str, Any]:
    """Record one action with the exact case and evidence shown to the reviewer."""
    if action not in ACTION_NAMES:
        raise ValueError(f"invalid review action: {action}")
    cases = [
        case
        for side in ("bank", "operation")
        for case in result["cases"][side]
        if case["subject_id"] == case_id
    ]
    if len(cases) != 1:
        raise ValueError(f"unknown or ambiguous case: {case_id}")
    case = cases[0]
    if link_id not in case["alternatives"]:
        raise ValueError(f"link is not a case alternative: {link_id}")
    matches = [link for link in result["links"] if link["link_id"] == link_id]
    if len(matches) != 1:
        raise ValueError(f"unknown or duplicated link: {link_id}")
    events = read_review_events(path)
    if action == "undo":
        outstanding = 0
        for past in events:
            if past["link"]["link_id"] != link_id:
                continue
            outstanding += -1 if past["action"] == "undo" else 1
        if outstanding < 1:
            raise ValueError("no review action to undo")
    event = {
        "sequence": len(events) + 1,
        "recorded_at": datetime.now(UTC).isoformat(),
        "action": action,
        "case": case,
        "link": matches[0],
        "alternatives": [
            item for item in result["links"] if item["link_id"] in case["alternatives"]
        ],
        "related_cases": [
            related
            for side in ("bank", "operation")
            for related in result["cases"][side]
            if link_id in related["alternatives"]
        ],
        "rules_version": result["rules_version"],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(event, sort_keys=True, ensure_ascii=False) + "\n").encode(
        "utf-8"
    )
    descriptor = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
    try:
        if os.write(descriptor, payload) != len(payload):
            raise OSError("incomplete review journal write")
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    return event
