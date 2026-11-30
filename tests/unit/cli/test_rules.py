import json

from click.testing import CliRunner

from cli.main import cli


def test_rules_json_exposes_independent_versioned_contract():
    result = CliRunner().invoke(cli, ["rules", "--json"])
    assert result.exit_code == 0, result.output
    document = json.loads(result.output)
    assert document["version"] == "1.0"
    assert document["auto_confirmation"]["case_coverage_verified"] is True
