"""Read-only coverage audit through the processor CLI."""

import json
from pathlib import Path

from click.testing import CliRunner

from cli.main import cli


def test_audit_reports_current_sources_and_unverified_intervals(tmp_path: Path) -> None:
    valid = "BBVA-Visa-Autorizaciones-valid.csv"
    partial = "BBVA-Visa-Autorizaciones-partial.csv"
    unverified = "BBVA-Visa-Autorizaciones-unverified.csv"
    empty = "BBVA-Visa-Autorizaciones-empty.csv"
    unknown = "BBVA-Visa-Autorizaciones-unknown.csv"
    header = "Fecha;Establecimiento;Moneda;Importe\n"
    rows = header + "01/02/2025;Store;Pesos;3.00\n"
    for name in (valid, unverified, unknown):
        (tmp_path / name).write_text(rows)
    (tmp_path / partial).write_text(rows + "bad;Store;Pesos;4.00\n")
    (tmp_path / empty).write_text("")
    (tmp_path / "unsupported.txt").write_text("unsupported")
    interval = {"kind": "transaction_dates", "start": "2025-02-01", "end": "2025-02-28"}
    files = []
    for name in (
        valid,
        partial,
        unverified,
        empty,
        unknown,
        "missing.csv",
        "unsupported.txt",
    ):
        item = {"path": name, "system": "bbva_visa", "expected_coverage": []}
        if name == unknown:
            item["system"] = "unknown_source"
        if name in (valid, partial, unknown):
            item["expected_coverage"] = [interval]
            item["confirmed_export_range"] = {
                "start": interval["start"],
                "end": interval["end"],
            }
        files.append(item)
    declaration = tmp_path / "declaration.json"
    declaration.write_text(json.dumps({"schema_version": "1.0", "files": files}))
    batch = tmp_path / "batch"
    runner = CliRunner()
    exported = runner.invoke(
        cli, ["export", str(declaration), "--output-dir", str(batch)]
    )
    assert exported.exit_code == 0, exported.output
    (tmp_path / "undeclared.csv").write_text(rows)
    command = ["audit-coverage", str(declaration), str(batch)]
    audit = runner.invoke(cli, command)
    assert audit.exit_code == 0, audit.output
    report = json.loads(audit.output)
    entries = {entry["path"]: entry for entry in report["files"]}
    assert entries[valid]["activity"] == "observed"
    assert entries[valid]["issues"] == []
    assert entries[partial]["rows_discarded"] == 1
    assert "discarded_rows" in entries[partial]["issues"]
    assert "unrecognized_source_system" in entries[unknown]["issues"]
    assert entries[unverified]["activity"] == "unverified"
    assert "coverage_unverified" in entries[unverified]["issues"]
    assert "empty_file" in entries[empty]["issues"]
    assert "missing_current_file" in entries["missing.csv"]["issues"]
    assert "unsupported_format" in entries["unsupported.txt"]["issues"]
    assert not report["declared_coverage_verified"]
    [candidate] = report["undeclared_candidates"]
    assert candidate["path"] == "undeclared.csv"
    assert set(candidate["matching_declared_paths"]) == {valid, unverified, unknown}
    assert report["discovery_scan_errors"] == []
    assert (
        sum(r["rows_emitted"] for r in report["emitted_by_file_currency_period"]) == 4
    )
    assert {r["currency"] for r in report["emitted_by_file_currency_period"]} == {"ARS"}
    assert {r["period"] for r in report["emitted_by_file_currency_period"]} == {
        "2025-02"
    }
    (tmp_path / valid).write_text(rows + "02/02/2025;Store;Pesos;5.00\n")
    revised = runner.invoke(cli, command)
    assert revised.exit_code == 0
    assert "source_revision" in json.loads(revised.output)["files"][0]["issues"]
    (batch / "movements.jsonl").write_bytes(b"changed")
    tampered = runner.invoke(cli, command)
    assert tampered.exit_code != 0
    assert "digest mismatch" in tampered.output
