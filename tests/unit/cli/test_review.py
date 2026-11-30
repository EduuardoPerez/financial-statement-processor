import json

from click.testing import CliRunner

from cli.main import cli
from infrastructure.review_journal import read_review_decisions, read_review_events


def source_result(tmp_path):
    result = {
        "schema_version": "1.0",
        "rules_version": "1.0",
        "links": [
            {
                "link_id": "link:one",
                "status": "pending_review",
                "evidence_digest": "abc",
                "observation_ids": ["bank", "mp"],
                "evidence": ["amount_equal"],
                "conflicts": [],
                "review_context": {"budget_date": None, "installment_number": None},
            }
        ],
        "cases": {
            "bank": [
                {
                    "subject_id": "bank",
                    "alternatives": ["link:one"],
                    "status": "candidate_review",
                }
            ],
            "operation": [
                {
                    "subject_id": "operation",
                    "alternatives": ["link:one"],
                    "status": "candidate_review",
                }
            ],
        },
    }
    path = tmp_path / "result.json"
    path.write_text(json.dumps(result))
    return path


def test_review_shows_one_case_and_actions_resume(tmp_path) -> None:
    result_path = source_result(tmp_path)
    journal = tmp_path / "review.jsonl"
    runner = CliRunner()
    shown = runner.invoke(cli, ["review", str(result_path), "--journal", str(journal)])
    assert shown.exit_code == 0, shown.output
    assert "bank" in shown.output
    assert "link:one" in shown.output
    assert "amount_equal" in shown.output
    assert "unknown" in shown.output
    confirmed = runner.invoke(
        cli,
        [
            "review",
            str(result_path),
            "--journal",
            str(journal),
            "--case-id",
            "bank",
            "--link-id",
            "link:one",
            "--action",
            "confirm",
        ],
    )
    assert confirmed.exit_code == 0, confirmed.output
    assert read_review_decisions(journal)[0]["action"] == "confirm"
    resumed = runner.invoke(cli, ["review-decisions", "--journal", str(journal)])
    assert resumed.exit_code == 0, resumed.output
    assert json.loads(resumed.output)[0]["link_id"] == "link:one"
    assert len(read_review_events(journal)) == 1


def test_review_rejects_unselected_action_without_writing(tmp_path) -> None:
    result_path = source_result(tmp_path)
    journal = tmp_path / "review.jsonl"
    invoked = CliRunner().invoke(
        cli,
        ["review", str(result_path), "--journal", str(journal), "--action", "confirm"],
    )
    assert invoked.exit_code != 0
    assert not journal.exists()


def test_changed_evidence_reopens_confirmed_case_in_cli(tmp_path) -> None:
    result_path = source_result(tmp_path)
    journal = tmp_path / "review.jsonl"
    runner = CliRunner()
    runner.invoke(
        cli,
        [
            "review",
            str(result_path),
            "--journal",
            str(journal),
            "--case-id",
            "bank",
            "--link-id",
            "link:one",
            "--action",
            "confirm",
        ],
    )
    changed = json.loads(result_path.read_text())
    changed["links"][0]["evidence_digest"] = "changed"
    result_path.write_text(json.dumps(changed))
    shown = runner.invoke(cli, ["review", str(result_path), "--journal", str(journal)])
    assert shown.exit_code == 0, shown.output
    assert "Case bank" in shown.output
