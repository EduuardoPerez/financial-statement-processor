import json
import stat

from infrastructure.review_journal import ReviewJournal, review_cases


def result():
    link = {
        "link_id": "link:one",
        "relationship_type": "bank_operation",
        "participants": {"bank": ["bank:1"], "operation": ["mp:1"]},
        "observation_ids": ["bank-1", "mp-1"],
        "evidence": ["merchant_overlap"],
        "conflicts": ["sign_conflict"],
        "coverage": {"bank-1": True, "mp-1": True},
        "evidence_digest": "digest-1",
        "review_context": {
            "installment": {"number": 2, "total": 3},
            "budget_date": None,
        },
    }
    return {
        "schema_version": "1.0",
        "rules_version": "1.0",
        "links": [link],
        "cases": {
            "bank": [{"subject_id": "bank-1", "alternatives": ["link:one"]}],
            "operation": [],
        },
    }


def test_actions_resume_undo_and_preserve_history(tmp_path):
    source = result()
    cases = review_cases(source)
    journal_path = tmp_path / "review.sqlite"
    with ReviewJournal(journal_path) as journal:
        journal.record(cases[0], "select", "link:one")
        assert journal.current_action(cases[0]) == ("select", "link:one")
        journal.record(cases[0], "confirm", "link:one")
        assert journal.decisions(cases) == [
            {
                "link_id": "link:one",
                "action": "confirm",
                "evidence_digest": "digest-1",
                "rules_version": "1.0",
                "observation_ids": ["bank-1", "mp-1"],
            }
        ]
        journal.record(cases[0], "undo")
        assert journal.decisions(cases) == []
        journal.record(cases[0], "pending")
        journal.record(cases[0], "separate", "link:one")
        assert len(journal.events()) == 5
        assert all(
            json.loads(event["snapshot_json"])["alternatives"] == ["link:one"]
            for event in journal.events()
        )
    with ReviewJournal(journal_path) as resumed:
        assert resumed.decisions(cases)[0]["action"] == "separate"


def test_changed_evidence_alternatives_coverage_and_rules_reopen(tmp_path):
    source = result()
    old_case = review_cases(source)[0]
    with ReviewJournal(tmp_path / "review.sqlite") as journal:
        journal.record(old_case, "confirm", "link:one")
        for change in (
            "evidence",
            "alternatives",
            "coverage",
            "rules",
            "participants",
            "link_id",
            "conflicts",
        ):
            changed = result()
            if change == "evidence":
                changed["links"][0]["evidence_digest"] = "digest-2"
            elif change == "alternatives":
                changed["cases"]["bank"][0]["alternatives"].append("link:two")
                alternative = changed["links"][0].copy()
                alternative["link_id"] = "link:two"
                changed["links"].append(alternative)
            elif change == "coverage":
                changed["links"][0]["coverage"]["mp-1"] = False
            elif change == "participants":
                changed["links"][0]["participants"]["operation"] = ["mp:2"]
            elif change == "link_id":
                changed["links"][0]["link_id"] = "link:changed"
                changed["cases"]["bank"][0]["alternatives"] = ["link:changed"]
            elif change == "conflicts":
                changed["links"][0]["conflicts"] = []
            else:
                changed["rules_version"] = "2.0"
            assert journal.decisions(review_cases(changed)) == []
        assert journal.decisions([old_case])[0]["action"] == "confirm"


def test_export_retains_stale_decision_context_for_matcher(tmp_path):
    old_case = review_cases(result())[0]
    with ReviewJournal(tmp_path / "review.sqlite") as journal:
        journal.record(old_case, "confirm", "link:one")
        for change in (
            "evidence_digest",
            "participants",
            "alternatives",
            "rules_version",
        ):
            changed = result()
            if change == "evidence_digest":
                changed["links"][0]["evidence_digest"] = "digest-2"
            elif change == "participants":
                changed["links"][0]["participants"]["operation"] = ["mp:2"]
                changed["links"][0]["link_id"] = "link:changed"
                changed["cases"]["bank"][0]["alternatives"] = ["link:changed"]
            elif change == "alternatives":
                changed["links"].append({**changed["links"][0], "link_id": "link:two"})
                changed["cases"]["bank"][0]["alternatives"].append("link:two")
            else:
                changed["rules_version"] = "2.0"
            current_cases = review_cases(changed)
            assert journal.current_action(current_cases[0]) is None
            assert journal.export_decisions(current_cases) == [
                {
                    "link_id": "link:one",
                    "action": "confirm",
                    "evidence_digest": "digest-1",
                    "rules_version": "1.0",
                    "observation_ids": ["bank-1", "mp-1"],
                }
            ]


def test_review_journal_file_is_private(tmp_path):
    path = tmp_path / "review.sqlite"
    with ReviewJournal(path) as journal:
        journal.record(review_cases(result())[0], "pending")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    path.chmod(0o644)
    with ReviewJournal(path):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_matcher_status_projection_does_not_invalidate_review(tmp_path):
    source = result()
    original = review_cases(source)
    with ReviewJournal(tmp_path / "review.sqlite") as journal:
        journal.record(original[0], "confirm", "link:one")
        source["links"][0]["status"] = "confirmed_reviewed"
        source["links"][0]["decision"] = "confirm"
        assert journal.decisions(review_cases(source))[0]["action"] == "confirm"


def test_history_export_keeps_only_active_distinct_human_cases(tmp_path):
    first = review_cases(result())[0]
    second = {**first, "case_id": "bank:second"}
    with ReviewJournal(tmp_path / "review.sqlite") as journal:
        journal.record(first, "confirm", "link:one")
        journal.record(first, "confirm", "link:one")
        journal.record(second, "separate", "link:one")
        journal.record(second, "undo")
        history = journal.export_history()
    assert history["schema_version"] == "1.0"
    assert history["cases"] == [
        {
            "case_id": first["case_id"],
            "action": "confirm",
            "link_id": "link:one",
            "snapshot": first,
        }
    ]


def test_invalid_result_or_unknown_selection_is_rejected(tmp_path):
    import pytest

    with pytest.raises(ValueError, match="schema_version"):
        review_cases({})
    broken = result()
    broken["cases"]["bank"][0]["alternatives"] = ["link:missing"]
    with pytest.raises(ValueError, match="unknown link"):
        review_cases(broken)
    case = review_cases(result())[0]
    with ReviewJournal(tmp_path / "review.sqlite") as journal:
        with pytest.raises(ValueError, match="alternative"):
            journal.record(case, "confirm", "link:other")
