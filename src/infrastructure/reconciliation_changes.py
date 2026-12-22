"""Deterministic comparison of two exported reconciliation packages."""

import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from .reconciliation_export import _digest


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode()


def _load(package: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    manifest = json.loads((package / "manifest.json").read_text(encoding="utf-8"))
    if manifest["schema_version"] != "1.0":
        raise ValueError("Unsupported package version")
    movement = manifest["movements"]
    if movement["path"] != "movements.jsonl":
        raise ValueError("Unexpected movement path")
    payload = (package / movement["path"]).read_bytes()
    if _digest(payload) != movement["sha256"]:
        raise ValueError("Movement digest mismatch")
    records = [json.loads(line) for line in payload.splitlines() if line.strip()]
    if len(records) != movement["record_count"]:
        raise ValueError("Movement count mismatch")
    expected: Counter[tuple[str, str]] = Counter()
    paths = set()
    for entry in manifest["expected_files"]:
        if entry["path"] in paths:
            raise ValueError("Duplicate input path")
        paths.add(entry["path"])
        expected[entry["file_id"], entry["system"]] += entry["rows_emitted"]
    actual = Counter((r["source"]["file_id"], r["source"]["system"]) for r in records)
    if actual != expected:
        raise ValueError("File observation counts differ from manifest")
    return manifest, records


def _groups(manifest: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in manifest["expected_files"]:
        groups[item["file_id"]].append(item)
    return dict(groups)


def _paths(entries: list[dict[str, Any]]) -> list[str]:
    return sorted(item["path"] for item in entries)


def _observations(records: list[dict[str, Any]]) -> dict[str, Counter[bytes]]:
    groups: dict[str, Counter[bytes]] = defaultdict(Counter)
    for record in records:
        groups[record["observation_id"]][_canonical(record)] += 1
    return dict(groups)


def compare_packages(previous: Path, current: Path) -> dict[str, Any]:
    """Identify changes without transferring review decisions or deduplicating charges."""
    old, old_records = _load(previous)
    new, new_records = _load(current)
    old_files, new_files = _groups(old), _groups(new)
    old_paths = {item["path"]: item for item in old["expected_files"]}
    new_paths = {item["path"]: item for item in new["expected_files"]}
    old_obs, new_obs = _observations(old_records), _observations(new_records)
    shared_files = old_files.keys() & new_files.keys()
    shared_obs = old_obs.keys() & new_obs.keys()
    overlaps = []
    entries = sorted(new["expected_files"], key=lambda item: item["path"])
    for index, left in enumerate(entries):
        for right in entries[index + 1 :]:
            if left["system"] != right["system"] or left["file_id"] == right["file_id"]:
                continue
            for a in left["observed_coverage"]:
                for b in right["observed_coverage"]:
                    start, end = max(a["start"], b["start"]), min(a["end"], b["end"])
                    if a["kind"] == b["kind"] and start <= end:
                        overlaps.append(
                            {
                                "paths": [left["path"], right["path"]],
                                "system": left["system"],
                                "kind": a["kind"],
                                "start": start,
                                "end": end,
                            }
                        )
    previous_digest, current_digest = _digest(_canonical(old)), _digest(_canonical(new))
    return {
        "schema_version": "1.0",
        "previous_manifest_digest": previous_digest,
        "current_manifest_digest": current_digest,
        "previous_movements_digest": old["movements"]["sha256"],
        "current_movements_digest": new["movements"]["sha256"],
        "downstream_rebuild_required": previous_digest != current_digest,
        "added_file_ids": sorted(new_files.keys() - old_files.keys()),
        "removed_file_ids": sorted(old_files.keys() - new_files.keys()),
        "revised_paths": [
            {
                "path": path,
                "previous_file_id": old_paths[path]["file_id"],
                "current_file_id": new_paths[path]["file_id"],
            }
            for path in sorted(old_paths.keys() & new_paths.keys())
            if old_paths[path]["file_id"] != new_paths[path]["file_id"]
        ],
        "changed_paths_for_same_file": [
            {
                "file_id": file_id,
                "previous_paths": _paths(old_files[file_id]),
                "current_paths": _paths(new_files[file_id]),
            }
            for file_id in sorted(shared_files)
            if _paths(old_files[file_id]) != _paths(new_files[file_id])
        ],
        "changed_file_metadata_ids": sorted(
            file_id
            for file_id in shared_files
            if {
                _canonical({k: v for k, v in item.items() if k != "path"})
                for item in old_files[file_id]
            }
            != {
                _canonical({k: v for k, v in item.items() if k != "path"})
                for item in new_files[file_id]
            }
        ),
        "repeated_files": [
            {
                "file_id": file_id,
                "paths": _paths(group),
                "consistent_metadata": len(
                    {
                        _canonical({k: v for k, v in item.items() if k != "path"})
                        for item in group
                    }
                )
                == 1,
            }
            for file_id, group in sorted(new_files.items())
            if len(group) > 1
        ],
        "overlapping_intervals": sorted(overlaps, key=_canonical),
        "added_observation_ids": sorted(new_obs.keys() - old_obs.keys()),
        "removed_observation_ids": sorted(old_obs.keys() - new_obs.keys()),
        "changed_observation_ids": sorted(
            key for key in shared_obs if set(old_obs[key]) != set(new_obs[key])
        ),
        "changed_observation_multiplicity": [
            {
                "observation_id": key,
                "previous_count": sum(old_obs[key].values()),
                "current_count": sum(new_obs[key].values()),
            }
            for key in sorted(shared_obs)
            if sum(old_obs[key].values()) != sum(new_obs[key].values())
        ],
        "conflicting_current_observation_ids": sorted(
            key for key, values in new_obs.items() if len(values) > 1
        ),
        "current_complete": new["complete"],
    }
