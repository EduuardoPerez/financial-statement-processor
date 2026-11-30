import json

import pytest

from infrastructure.review_journal import (
    append_review_action,
    read_review_decisions,
    read_review_events,
)


def result(digest: str = "evidence") -> dict:
    return {
        "schema_version": "1.0",
        "rules_version": "1.0",
        "links": [
            {
                "link_id": "link:alpha",
                "status": "pending_review",
                "evidence_digest": digest,
                "observation_ids": ["bank-1", "mp-1"],
                "evidence": ["merchant_overlap", "nearby_date"],
                "conflicts": [],
                "provenance": [{"observation_id": "bank-1"}],
            }
        ],
        "cases": {
            "bank": [
                {
                    "subject_id": "bank-1",
                    "alternatives": ["link:alpha"],
                    "status": "candidate_review",
                }
            ],
            "operation": [
                {
                    "subject_id": "op-1",
                    "alternatives": ["link:alpha"],
                    "status": "candidate_review",
                }
            ],
        },
    }


def test_actions_persist_context_and_resume_latest_decision(tmp_path) -> None:
    path = tmp_path / "review.jsonl"
    source = result()
    append_review_action(path, source, "bank-1", "link:alpha", "select")
    append_review_action(path, source, "bank-1", "link:alpha", "confirm")
    events = read_review_events(path)
    assert [item["action"] for item in events] == ["select", "confirm"]
    assert events[0]["case"]["alternatives"] == ["link:alpha"]
    assert events[0]["alternatives"][0]["link_id"] == "link:alpha"
    assert events[0]["link"]["evidence"] == ["merchant_overlap", "nearby_date"]
    assert read_review_decisions(path) == [
        {
            "link_id": "link:alpha",
            "action": "confirm",
            "evidence_digest": "evidence",
            "rules_version": "1.0",
            "observation_ids": ["bank-1", "mp-1"],
        }
    ]
    append_review_action(path, source, "bank-1", "link:alpha", "undo")
    assert len(read_review_events(path)) == 3
    assert read_review_decisions(path)[0]["action"] == "pending"
    append_review_action(path, source, "bank-1", "link:alpha", "undo")
    assert read_review_decisions(path) == []
    with pytest.raises(ValueError, match="no review action"):
        append_review_action(path, source, "bank-1", "link:alpha", "undo")
    assert len(read_review_events(path)) == 4


def test_pending_action_is_persisted_and_changed_evidence_is_not_rewritten(
    tmp_path,
) -> None:
    path = tmp_path / "review.jsonl"
    append_review_action(path, result(), "bank-1", "link:alpha", "pending")
    assert read_review_decisions(path)[0]["action"] == "pending"
    assert read_review_decisions(path)[0]["evidence_digest"] == "evidence"
    assert result("changed")["links"][0]["evidence_digest"] == "changed"


def test_new_identity_review_supersedes_older_decision_for_same_observations(
    tmp_path,
) -> None:
    path = tmp_path / "review.jsonl"
    original = result()
    append_review_action(path, original, "bank-1", "link:alpha", "confirm")
    changed = result("changed")
    changed["links"][0]["link_id"] = "link:new-identity"
    changed["cases"]["bank"][0]["alternatives"] = ["link:new-identity"]
    changed["cases"]["operation"][0]["alternatives"] = ["link:new-identity"]
    append_review_action(path, changed, "bank-1", "link:new-identity", "confirm")
    assert read_review_decisions(path) == [
        {
            "link_id": "link:new-identity",
            "action": "confirm",
            "evidence_digest": "changed",
            "rules_version": "1.0",
            "observation_ids": ["bank-1", "mp-1"],
        }
    ]


def test_invalid_case_or_link_does_not_write(tmp_path) -> None:
    path = tmp_path / "review.jsonl"
    with pytest.raises(ValueError, match="case"):
        append_review_action(path, result(), "missing", "link:alpha", "confirm")
    with pytest.raises(ValueError, match="alternative"):
        append_review_action(path, result(), "bank-1", "link:missing", "confirm")
    assert not path.exists()


def test_corrupt_journal_is_rejected_instead_of_truncated(tmp_path) -> None:
    path = tmp_path / "review.jsonl"
    append_review_action(path, result(), "bank-1", "link:alpha", "confirm")
    with path.open("a") as stream:
        stream.write("not-json\n")
    with pytest.raises(ValueError, match="line 2"):
        read_review_events(path)
    assert json.loads(path.read_text().splitlines()[0])["action"] == "confirm"
