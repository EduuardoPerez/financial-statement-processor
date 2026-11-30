import json

from click.testing import CliRunner

from cli.main import cli


def sample_result():
    return {
        "schema_version": "1.0",
        "rules_version": "1.0",
        "links": [
            {
                "link_id": "link:example",
                "relationship_type": "bank_operation",
                "participants": {"bank": ["bank:example"], "operation": ["mp:example"]},
                "observation_ids": ["bank-1", "mp-1"],
                "evidence": ["merchant_overlap"],
                "conflicts": ["sign_conflict"],
                "coverage": {"bank-1": True, "mp-1": False},
                "evidence_digest": "digest",
                "review_context": {
                    "installment": {"number": 2, "total": 3},
                    "budget_date": None,
                    "observations": [
                        {"amount": "10.00", "currency": "ARS", "dates": []}
                    ],
                },
            }
        ],
        "cases": {
            "bank": [{"subject_id": "bank-1", "alternatives": ["link:example"]}],
            "operation": [],
        },
    }


def test_review_cli_records_and_resumes_synthetic_case(tmp_path):
    result = sample_result()
    result_path = tmp_path / "result.json"
    result_path.write_text(json.dumps(result))
    journal = tmp_path / "review.sqlite"
    decisions = tmp_path / "decisions.json"
    arguments = [
        "review",
        str(result_path),
        "--journal",
        str(journal),
        "--decisions-output",
        str(decisions),
    ]
    first = CliRunner().invoke(cli, arguments, input="2\n1\n")
    assert first.exit_code == 0, first.output
    assert "sign_conflict" in first.output
    assert "budget_date" in first.output
    assert json.loads(decisions.read_text())[0]["action"] == "confirm"
    second = CliRunner().invoke(cli, arguments)
    assert second.exit_code == 0, second.output
    assert "No pending cases" in second.output
    undone = CliRunner().invoke(cli, [*arguments, "--revisit"], input="5\n")
    assert undone.exit_code == 0, undone.output
    assert json.loads(decisions.read_text()) == []
    left_pending = CliRunner().invoke(cli, arguments, input="4\n")
    assert left_pending.exit_code == 0, left_pending.output
    assert "Case bank:bank-1" in CliRunner().invoke(cli, arguments, input="6\n").output


def test_review_cli_reopens_changed_case_and_exports_prior_context(tmp_path):
    source = sample_result()
    result_path = tmp_path / "result.json"
    result_path.write_text(json.dumps(source))
    decisions_path = tmp_path / "decisions.json"
    arguments = [
        "review",
        str(result_path),
        "--journal",
        str(tmp_path / "review.sqlite"),
        "--decisions-output",
        str(decisions_path),
    ]
    assert CliRunner().invoke(cli, arguments, input="2\n1\n").exit_code == 0
    source["links"][0]["evidence_digest"] = "digest-2"
    result_path.write_text(json.dumps(source))
    reopened = CliRunner().invoke(cli, arguments, input="6\n")
    assert reopened.exit_code == 0, reopened.output
    assert "Case bank:bank-1" in reopened.output
    assert json.loads(decisions_path.read_text()) == [
        {
            "link_id": "link:example",
            "action": "confirm",
            "evidence_digest": "digest",
            "rules_version": "1.0",
            "observation_ids": ["bank-1", "mp-1"],
        }
    ]
