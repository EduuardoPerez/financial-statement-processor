import json
from datetime import date

from click.testing import CliRunner

from cli.main import cli
from domain.reconciliation_rules import budget_date


def test_rules_json_exposes_independent_versioned_contract():
    result = CliRunner().invoke(cli, ["rules", "--json"])
    assert result.exit_code == 0, result.output
    document = json.loads(result.output)
    assert document["version"] == "1.0"
    assert document["auto_confirmation"]["case_coverage_verified"] is True
    assert document["date_policy"] == {
        "installment_one": "verified_purchase_date",
        "later_installments": "purchase_month_first_day_shifted_by_number_minus_one",
        "preserve_statement_close": True,
        "unknown_timestamp_timezone": "pending",
    }
    assert budget_date(date(2026, 12, 31), 2) == date(2027, 1, 1)
