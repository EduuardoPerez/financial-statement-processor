import json

from click.testing import CliRunner

from cli.main import cli
from infrastructure.review_journal import ReviewJournal, review_cases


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


def test_review_history_cli_exports_without_changing_journal(tmp_path):
    source = sample_result()
    result_path = tmp_path / "result.json"
    result_path.write_text(json.dumps(source))
    journal = tmp_path / "review.sqlite"
    decisions = tmp_path / "decisions.json"
    assert (
        CliRunner()
        .invoke(
            cli,
            [
                "review",
                str(result_path),
                "--journal",
                str(journal),
                "--decisions-output",
                str(decisions),
            ],
            input="2\n1\n",
        )
        .exit_code
        == 0
    )
    before = journal.read_bytes()
    history = tmp_path / "history.json"
    exported = CliRunner().invoke(
        cli,
        [
            "review-history",
            "--journal",
            str(journal),
            "--result",
            str(result_path),
            "--output",
            str(history),
        ],
    )
    assert exported.exit_code == 0, exported.output
    assert json.loads(history.read_text())["cases"][0]["action"] == "confirm"
    assert journal.read_bytes() == before


def test_review_history_cli_does_not_change_journal_permissions(tmp_path):
    source = sample_result()
    result_path = tmp_path / "result.json"
    result_path.write_text(json.dumps(source))
    case = review_cases(source)[0]
    journal = tmp_path / "review.sqlite"
    with ReviewJournal(journal) as store:
        store.record(case, "separate", "link:example")
    journal.chmod(0o644)
    history = tmp_path / "history.json"
    exported = CliRunner().invoke(
        cli,
        [
            "review-history",
            "--journal",
            str(journal),
            "--result",
            str(result_path),
            "--output",
            str(history),
        ],
    )
    assert exported.exit_code == 0, exported.output
    assert journal.stat().st_mode & 0o777 == 0o644


def test_review_history_excludes_case_invalidated_by_current_result(tmp_path):
    source = sample_result()
    result_path = tmp_path / "result.json"
    result_path.write_text(json.dumps(source))
    case = review_cases(source)[0]
    journal = tmp_path / "review.sqlite"
    with ReviewJournal(journal) as store:
        store.record(case, "confirm", "link:example")
    source["links"][0]["evidence_digest"] = "changed"
    result_path.write_text(json.dumps(source))
    history = tmp_path / "history.json"
    exported = CliRunner().invoke(
        cli,
        [
            "review-history",
            "--journal",
            str(journal),
            "--result",
            str(result_path),
            "--output",
            str(history),
        ],
    )
    assert exported.exit_code == 0, exported.output
    assert json.loads(history.read_text())["cases"] == []


def test_review_shows_suggestion_but_requires_explicit_action(tmp_path):
    import hashlib

    source = sample_result()
    result_path = tmp_path / "result.json"
    result_path.write_text(json.dumps(source))
    digest = hashlib.sha256(
        json.dumps(
            source, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode()
    ).hexdigest()
    suggestions = tmp_path / "suggestions.json"
    suggestions.write_text(
        json.dumps(
            {
                "schema_version": "1.1",
                "result_digest": digest,
                "history_digest": hashlib.sha256(b"[]").hexdigest(),
                "suggestions": [
                    {
                        "case_id": "bank:bank-1",
                        "link_id": "link:example",
                        "action": "separate",
                        "precedents": ["a", "b", "c"],
                        "reason": "three independent matching decisions, none opposed",
                    }
                ],
            }
        )
    )
    journal = tmp_path / "review.sqlite"
    decisions = tmp_path / "decisions.json"
    args = [
        "review",
        str(result_path),
        "--journal",
        str(journal),
        "--decisions-output",
        str(decisions),
        "--suggestions",
        str(suggestions),
    ]
    shown = CliRunner().invoke(cli, args, input="6\n")
    assert shown.exit_code == 0, shown.output
    assert "Suggested: separate" in shown.output
    assert "three independent" in shown.output
    assert json.loads(decisions.read_text()) == []
    source["rules_version"] = "2.0"
    result_path.write_text(json.dumps(source))
    stale = CliRunner().invoke(cli, args)
    assert stale.exit_code != 0
    assert "stale" in stale.output.lower()


def test_review_rejects_changed_effective_history_before_prompt(tmp_path):
    import hashlib

    source = sample_result()
    result_path = tmp_path / "result.json"
    result_path.write_text(json.dumps(source))
    case = review_cases(source)[0]
    journal = tmp_path / "review.sqlite"
    with ReviewJournal(journal) as store:
        store.record(case, "select", "link:example")
    report = {
        "schema_version": "1.1",
        "result_digest": hashlib.sha256(
            json.dumps(
                source, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            ).encode()
        ).hexdigest(),
        "history_digest": hashlib.sha256(b"[]").hexdigest(),
        "suggestions": [],
    }
    suggestions = tmp_path / "suggestions.json"
    suggestions.write_text(json.dumps(report))
    decisions = tmp_path / "decisions.json"
    args = [
        "review",
        str(result_path),
        "--journal",
        str(journal),
        "--decisions-output",
        str(decisions),
        "--suggestions",
        str(suggestions),
    ]
    unchanged = CliRunner().invoke(cli, args, input="6\n")
    assert unchanged.exit_code == 0, unchanged.output
    with ReviewJournal(journal) as store:
        store.record(case, "confirm", "link:example")
    stale = CliRunner().invoke(cli, args)
    assert stale.exit_code != 0
    assert "stale" in stale.output.lower()
    assert "Action:" not in stale.output
    with ReviewJournal(journal) as store:
        store.record(case, "undo")
    restored = CliRunner().invoke(cli, args, input="6\n")
    assert restored.exit_code == 0, restored.output


def test_review_rejects_legacy_suggestion_report(tmp_path):
    source = sample_result()
    result_path = tmp_path / "result.json"
    result_path.write_text(json.dumps(source))
    suggestions = tmp_path / "suggestions.json"
    suggestions.write_text(json.dumps({"schema_version": "1.0", "suggestions": []}))
    response = CliRunner().invoke(
        cli,
        [
            "review",
            str(result_path),
            "--journal",
            str(tmp_path / "review.sqlite"),
            "--decisions-output",
            str(tmp_path / "out.json"),
            "--suggestions",
            str(suggestions),
        ],
    )
    assert response.exit_code != 0
    assert "unsupported" in response.output.lower()
