"""Audit a declared reconciliation package against its current source files."""

import json
from collections import Counter
from pathlib import Path
from typing import Any

from domain.factories import ParserFactory

from .reconciliation_export import _covered, _digest, _interval

SOURCE_SYSTEMS = {
    "bbva_visa",
    "bbva_mastercard",
    "bbva_account",
    "macro_visa",
    "macro_account",
    "mercado_pago_balance",
    "mercado_pago_transactions",
}


def audit_coverage(
    declaration_path: Path, package: Path, factory: ParserFactory
) -> dict[str, Any]:
    """Report recorded extraction coverage and current source drift, without writes."""
    declaration = json.loads(declaration_path.read_text(encoding="utf-8"))
    manifest = json.loads((package / "manifest.json").read_text(encoding="utf-8"))
    if declaration["schema_version"] != "1.0" or manifest["schema_version"] != "1.0":
        raise ValueError("Unsupported coverage input version")
    entries = manifest["expected_files"]
    declared = {item["path"]: item for item in declaration["files"]}
    if len(declared) != len(declaration["files"]):
        raise ValueError("Duplicate declared path")
    if len({entry["path"] for entry in entries}) != len(entries):
        raise ValueError("Duplicate manifest path")
    if set(declared) != {entry["path"] for entry in entries}:
        raise ValueError("Declaration and manifest paths differ")
    scope = []
    for entry in entries:
        item = declared[entry["path"]]
        if (
            item["system"] != entry["system"]
            or [_interval(interval) for interval in item["expected_coverage"]]
            != entry["expected_coverage"]
        ):
            raise ValueError("Declaration and manifest coverage differ")
        scope.append({"declaration": item, "sha256": entry["sha256"]})
    scope.sort(key=lambda item: item["declaration"]["path"])
    if (
        _digest(json.dumps(scope, sort_keys=True, ensure_ascii=False).encode())
        != manifest["batch_id"]
    ):
        raise ValueError("Declaration differs from exported batch")

    movement = manifest["movements"]
    if movement["path"] != "movements.jsonl":
        raise ValueError("Unexpected movement path")
    payload = (package / movement["path"]).read_bytes()
    if _digest(payload) != movement["sha256"]:
        raise ValueError("Movement digest mismatch")
    records = [json.loads(line) for line in payload.splitlines() if line.strip()]
    if len(records) != movement["record_count"]:
        raise ValueError("Movement count mismatch")

    expected_counts: Counter[str] = Counter()
    source_systems = {}
    for entry in entries:
        expected_counts[entry["file_id"]] += entry["rows_emitted"]
        source_systems[entry["file_id"]] = entry["system"]
    actual_counts: Counter[str] = Counter()
    dimensions: Counter[tuple[str, str, str, str]] = Counter()
    for record in records:
        source = record["source"]
        file_id = source["file_id"]
        if source_systems.get(file_id) != source["system"]:
            raise ValueError("Movement refers to an unexpected source")
        actual_counts[file_id] += 1
        parsed = record["parsed"]
        dates = {item["role"]: item["value"] for item in parsed["dates"]}
        role = next(
            (
                r
                for r in ("statement_close", "transaction", "posted", "purchase")
                if r in dates
            ),
            "unknown",
        )
        period = dates.get(role, "unknown")[:7]
        dimensions[(file_id, parsed["currency"] or "unknown", role, period)] += 1
    if actual_counts != expected_counts:
        raise ValueError("Manifest emitted counts differ from movement counts")

    inventory = []
    supported_extensions = factory.get_supported_extensions()
    for entry in entries:
        relative = Path(entry["path"])
        if relative.is_absolute() or ".." in relative.parts or not relative.parts:
            raise ValueError("Input paths must be relative to the declaration")
        path = declaration_path.parent / relative
        issues = []
        try:
            current = path.read_bytes()
        except FileNotFoundError:
            current_hash = None
            issues.append("missing_current_file")
        except OSError:
            current_hash = None
            issues.append("unreadable_current_file")
        else:
            current_hash = _digest(current)
            if not current:
                issues.append("empty_file")
        if current_hash != entry["sha256"]:
            issues.append("source_revision")
        if relative.suffix.lower() not in supported_extensions:
            issues.append("unsupported_format")
        if entry["system"] not in SOURCE_SYSTEMS:
            issues.append("unrecognized_source_system")
        if entry["status"] != "complete":
            issues.append(entry["status"])
        if not entry["observed_coverage"] or not _covered(
            entry["expected_coverage"], entry["observed_coverage"]
        ):
            issues.append("coverage_unverified")
        if entry["rows_read"] != entry["rows_emitted"] + entry["rows_discarded"]:
            issues.append("row_conservation_failed")
        if entry["rows_discarded"]:
            issues.append("discarded_rows")
        activity = "unverified"
        if not issues:
            activity = (
                "observed" if entry["rows_emitted"] else "no_rows_in_verified_interval"
            )
        elif entry["rows_read"] == 0:
            issues.append("no_verified_data_rows")
        inventory.append(
            {
                **entry,
                "current_sha256": current_hash,
                "issues": issues,
                "activity": activity,
                # Parser counts cover data candidates. Structural exclusions are
                # not recorded by the v1 extractor and cannot be inferred.
                "rows_excluded": None,
            }
        )
    undeclared_candidates = []
    scan_errors = []
    for parent in sorted({Path(path).parent for path in declared}):
        try:
            candidates = sorted((declaration_path.parent / parent).iterdir())
        except OSError:
            scan_errors.append(parent.as_posix())
            continue
        for candidate in candidates:
            candidate_relative = (parent / candidate.name).as_posix()
            if (
                candidate_relative in declared
                or candidate.suffix.lower() not in supported_extensions
            ):
                continue
            if not candidate.is_file():
                continue
            try:
                candidate_hash = _digest(candidate.read_bytes())
            except OSError:
                candidate_hash = None
            undeclared_candidates.append(
                {
                    "path": candidate_relative,
                    "sha256": candidate_hash,
                    "matching_declared_paths": [
                        item["path"]
                        for item in inventory
                        if candidate_hash and item["sha256"] == candidate_hash
                    ],
                }
            )
    return {
        "schema_version": "1.0",
        "batch_id": manifest["batch_id"],
        "manifest_complete": manifest["complete"],
        "declared_coverage_verified": manifest["complete"]
        and all(not item["issues"] for item in inventory),
        "undeclared_candidates": undeclared_candidates,
        "discovery_scan_errors": scan_errors,
        "files": inventory,
        "emitted_by_file_currency_period": [
            {
                "file_id": file_id,
                "system": source_systems[file_id],
                "currency": currency,
                "period_role": role,
                "period": period,
                "rows_emitted": count,
            }
            for (file_id, currency, role, period), count in sorted(dimensions.items())
        ],
    }
