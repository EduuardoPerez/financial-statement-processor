"""Check change reports against real synthetic exports."""

import json
from pathlib import Path

from click.testing import CliRunner

from cli.main import cli


def test_compare_reordered_repeated_overlapping_and_revised_exports(tmp_path: Path):
    runner = CliRunner()
    header = "Fecha;Establecimiento;Moneda;Importe;SOURCE_ID\n"
    first = "BBVA-Visa-Autorizaciones-first.csv"
    alias = "BBVA-Visa-Autorizaciones-renamed.csv"
    other = "BBVA-Visa-Autorizaciones-overlap.csv"
    interval = {"kind": "transaction_dates", "start": "2025-02-01", "end": "2025-02-28"}
    text = (
        header + "01/02/2025;Store;Pesos;3.00;0001\n01/02/2025;Store;Pesos;3.00;0002\n"
    )
    (tmp_path / first).write_text(text)
    (tmp_path / alias).write_text(text)
    (tmp_path / other).write_text(header + "01/02/2025;Store;Pesos;3.00;0003\n")

    def export(name, paths):
        declaration = tmp_path / f"{name}.json"
        declaration.write_text(
            json.dumps(
                {
                    "schema_version": "1.0",
                    "files": [
                        {
                            "path": p,
                            "system": "bbva_visa",
                            "expected_coverage": [interval],
                            "confirmed_export_range": {
                                "start": interval["start"],
                                "end": interval["end"],
                            },
                        }
                        for p in paths
                    ],
                }
            )
        )
        batch = tmp_path / name
        out = runner.invoke(
            cli, ["export", str(declaration), "--output-dir", str(batch)]
        )
        assert out.exit_code == 0, out.output
        return batch

    def compare(a, b):
        output = runner.invoke(cli, ["compare-packages", str(a), str(b)])
        assert output.exit_code == 0, output.output
        return json.loads(output.output)

    baseline = export("baseline", [first, other])
    reordered = export("reordered", [other, first])
    stable = compare(baseline, reordered)
    assert not stable["added_observation_ids"] and not stable["removed_observation_ids"]
    assert not stable["changed_observation_ids"]
    assert stable["downstream_rebuild_required"]
    renamed = export("renamed", [alias, other])
    report = compare(baseline, renamed)
    assert len(report["changed_paths_for_same_file"]) == 1
    assert not report["added_observation_ids"]
    repeated = export("repeated", [first, alias, other])
    report = compare(baseline, repeated)
    assert len(report["repeated_files"]) == 1
    assert report["repeated_files"][0]["consistent_metadata"]
    assert len(report["changed_observation_multiplicity"]) == 2
    assert not report["added_observation_ids"] and not report["removed_observation_ids"]
    assert len(report["overlapping_intervals"]) == 2
    assert not report["conflicting_current_observation_ids"]
    (tmp_path / first).write_text(text.replace("3.00;0002", "4.00;0002"))
    revised = export("revised", [first, other])
    report = compare(baseline, revised)
    assert len(report["revised_paths"]) == 1
    assert len(report["removed_observation_ids"]) == 2
    assert len(report["added_observation_ids"]) == 2
    assert report["downstream_rebuild_required"]
    assert compare(baseline, revised) == report
    (revised / "movements.jsonl").write_bytes(b"tampered")
    damaged = runner.invoke(cli, ["compare-packages", str(baseline), str(revised)])
    assert damaged.exit_code != 0
    assert "digest mismatch" in damaged.output
