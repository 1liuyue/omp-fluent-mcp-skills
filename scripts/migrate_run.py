"""Migrate a legacy run into a new revision-4 run without rewriting history.

Usage:
    python scripts/migrate_run.py SOURCE --dest NEW_RUN [--case CASE --dat DAT]

The source run is read-only. Inputs are copied and re-hashed, evidence is moved
into the new Human View / Evidence Store layout, every gate is reset to UNKNOWN
(or N/A for a proven false premise), and all prior sign-offs are discarded. The
new run is validated with ``validate_run.py --check-inputs``; closure remains
UNCLOSED until the evidence is reviewed and signed again.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SKILL_SCRIPTS = ROOT / ".omp" / "skills" / "fluent-sim-flow" / "scripts"
for path in (ROOT, SKILL_SCRIPTS):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from gate_table import CONTRACT_REVISION, STEPS_PATH, default_contract, required_gates  # noqa: E402
from init_run import init_run  # noqa: E402
from omp_platform.evidence_io import RunArtifactStore  # noqa: E402
from omp_platform.human_summary import write_human_summary  # noqa: E402
from omp_platform.run_index import upsert_run_index  # noqa: E402

VALIDATE_RUN = SKILL_SCRIPTS / "validate_run.py"
CONTROL_FILES = {
    "run.json",
    "gates.json",
    "outputs.json",
    "events.jsonl",
    "resource_status.json",
    "validation_receipt.json",
    "manifest.json",
    "current.json",
}
SOLVE_MODES = {"setup", "mesh", "resume", "fresh-solve"}


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return payload


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")


def _copy_tree(source: Path, destination: Path) -> None:
    if source.is_dir():
        shutil.copytree(source, destination, dirs_exist_ok=True)


def _source_layout(source: Path) -> dict[str, Path]:
    evidence = source / ".evidence"
    if evidence.is_dir():
        return {
            "control": evidence,
            "derived": evidence / "v1" / "evidence",
            "raw": evidence / "v1" / "receipts",
            "figures": source / "results" / "v1" / "figures",
            "tables": source / "results" / "v1" / "tables",
            "qa": evidence / "v1" / "qa",
            "reviews": evidence / "reviews",
            "logs": evidence / "logs",
            "checkpoints": evidence / "checkpoints",
        }
    return {
        "control": source,
        "derived": source / "derived",
        "raw": source / "raw",
        "figures": source / "figures",
        "tables": source / "tables",
        "qa": source / "qa",
        "reviews": source / "reviews",
        "logs": source / "logs",
        "checkpoints": source / "checkpoints",
    }


def _resolve_input(source: Path, raw: str) -> Path:
    path = Path(raw).expanduser()
    return path.resolve() if path.is_absolute() else (source / path).resolve()


def _input_specs(source: Path, run_doc: dict[str, Any]) -> list[str]:
    specs: list[str] = []
    for entry in run_doc.get("inputs") or []:
        if not isinstance(entry, dict):
            raise ValueError("run.json.inputs entries must be objects")
        role = str(entry.get("role") or "").strip()
        raw = str(entry.get("path") or "").strip()
        if not role or not raw:
            raise ValueError("every input needs a role and path")
        path = _resolve_input(source, raw)
        if not path.is_file():
            raise FileNotFoundError(f"migration input is missing: {path}")
        specs.append(f"{role}={path}")
    return specs


def _case_data_pair(
    source: Path,
    run_doc: dict[str, Any],
    case: str | None,
    dat: str | None,
) -> tuple[Path | None, Path | None]:
    if bool(case) != bool(dat):
        raise ValueError("--case and --dat must be supplied together")
    if case and dat:
        case_path, dat_path = Path(case).expanduser().resolve(), Path(dat).expanduser().resolve()
    else:
        roles = {
            str(entry.get("role")): _resolve_input(source, str(entry.get("path")))
            for entry in run_doc.get("inputs") or []
            if isinstance(entry, dict) and entry.get("role") in {"case", "data"}
        }
        case_path, dat_path = roles.get("case"), roles.get("data")
    if case_path is not None and dat_path is not None:
        if not case_path.is_file() or not dat_path.is_file():
            raise FileNotFoundError("case/data migration source does not exist")
        if case_path == dat_path:
            raise ValueError("case and data must be different files")
        return case_path, dat_path
    if run_doc.get("mode") in SOLVE_MODES:
        raise ValueError("solve-mode migration requires an explicit --case/--dat pair or case/data input roles")
    return None, None


def _copy_legacy_artifacts(source: Path, destination: Path, layout: dict[str, Path], case_path: Path | None, dat_path: Path | None) -> list[str]:
    copied: list[str] = []
    mappings = {
        "derived": destination / ".evidence" / "v1" / "evidence",
        "raw": destination / ".evidence" / "v1" / "receipts",
        "figures": destination / "results" / "v1" / "figures",
        "tables": destination / "results" / "v1" / "tables",
        "qa": destination / ".evidence" / "v1" / "qa",
        "reviews": destination / ".evidence" / "reviews",
        "logs": destination / ".evidence" / "logs",
        "checkpoints": destination / ".evidence" / "checkpoints",
    }
    for name, target in mappings.items():
        _copy_tree(layout[name], target)
        if layout[name].is_dir():
            copied.append(name)
    _copy_tree(source / "inputs", destination / "inputs")
    if (source / "inputs").is_dir():
        copied.append("inputs")

    known_dirs = set(mappings) | {"inputs", ".evidence", "results", "case"}
    legacy_dir = destination / ".evidence" / "v1" / "evidence" / "legacy"
    for child in sorted(source.iterdir()):
        if child.is_dir() and child.name not in known_dirs:
            _copy_tree(child, legacy_dir / child.name)
            copied.append(f"legacy/{child.name}")

    skipped = {path.resolve() for path in (case_path, dat_path) if path is not None}
    legacy_receipts = destination / ".evidence" / "v1" / "receipts" / "legacy"
    for name in ("validation_receipt.json", "README.md"):
        old = layout["control"] / name if name == "validation_receipt.json" else source / name
        if old.is_file():
            legacy_receipts.mkdir(parents=True, exist_ok=True)
            shutil.copy2(old, legacy_receipts / f"{name}.legacy")
            copied.append(f"legacy-file/{name}.legacy")
    for child in sorted(source.iterdir()):
        if not child.is_file() or child.name in CONTROL_FILES or child.name == "README.md":
            continue
        if child.resolve() in skipped:
            continue
        legacy_receipts.mkdir(parents=True, exist_ok=True)
        shutil.copy2(child, legacy_receipts / child.name)
        copied.append(f"legacy-file/{child.name}")
    return copied


def _reset_gates(source_doc: dict[str, Any], declared: list[str], contract: Any, now: str) -> dict[str, Any]:
    previous = {
        str(entry.get("name")): entry
        for entry in source_doc.get("gates") or []
        if isinstance(entry, dict)
    }
    entries: list[dict[str, Any]] = []
    for name in declared:
        old = previous.get(name, {})
        premise = contract.gates[name].premise_id
        false_premise = premise != "always" and source_doc.get("premises", {}).get(premise) is False
        entries.append(
            {
                "name": name,
                "premise": old.get("premise") or ("always" if premise == "always" else f"{premise}={source_doc.get('premises', {}).get(premise)}"),
                "criterion_ids": list(old.get("criterion_ids") or []),
                "verdict": "N/A" if false_premise else "UNKNOWN",
                "reason": "migrated to contract revision 4; re-validation and renewed sign-off required",
                "observed": old.get("observed") or {"value": None, "units": "", "window": ""},
                "evidence": list(old.get("evidence") or []),
                "evaluated_utc": now,
                "approver": None,
                "approval_method": None,
                "accepted_by": None,
                "consequence": None,
                "signoff": None,
            }
        )
    return {"contract_revision": CONTRACT_REVISION, "gates": entries}


def _reset_outputs(source_doc: dict[str, Any]) -> dict[str, Any]:
    outputs = json.loads(json.dumps(source_doc))
    outputs["contract_revision"] = CONTRACT_REVISION
    for entry in outputs.get("outputs") or []:
        if isinstance(entry, dict):
            entry["inspected"] = False
            if "inspection" in entry:
                entry["inspection"] = None
    for entry in outputs.get("figures") or []:
        if isinstance(entry, dict):
            entry["inspected"] = False
            entry["inspection"] = None
    return outputs


def _append_migration_event(destination: Path, source_events: Path, now: str, source: Path) -> None:
    target = destination / ".evidence" / "events.jsonl"
    events: list[dict[str, Any]] = []
    if source_events.is_file():
        for line in source_events.read_text(encoding="utf-8").splitlines():
            if line.strip():
                events.append(json.loads(line))
    if not events and target.is_file():
        events = [json.loads(line) for line in target.read_text(encoding="utf-8").splitlines() if line.strip()]
    seq = max((int(event.get("seq") or 0) for event in events if isinstance(event, dict)), default=0) + 1
    events.append(
        {
            "utc": now,
            "seq": seq,
            "phase": "frame",
            "action": "migrate_run",
            "target": ".evidence/run.json",
            "mutating": False,
            "before": str(source),
            "after": str(destination),
            "units": "",
            "reason": "legacy evidence copied into revision-4 layout; prior sign-offs reset",
            "validation": "passed",
            "readback": None,
            "checkpoint": None,
            "status": "success",
            "retry_of": None,
        }
    )
    target.write_text("".join(json.dumps(event, ensure_ascii=False) + "\n" for event in events), encoding="utf-8")


def _artifact_step(relative: str) -> str:
    name = Path(relative).name
    if name.startswith("l4a_"):
        return "validate_results"
    if name.startswith("l4b_") or "figure" in name or name.startswith("recipe_"):
        return "render_and_audit_figures"
    if name in {"gates.json", "validation_receipt.json", "migration.json"}:
        return "decide_delivery"
    if name in {"baseline.json", "mesh.json", "preflight_bundle.json", "setup_plausibility.json"}:
        return "validate_setup"
    if name in {"convergence_check.json", "series.json", "fluxes.json"}:
        return "audit_convergence_conservation"
    return "unknown"


def _register_manifest(destination: Path, case_rel: str | None, dat_rel: str | None) -> None:
    store = RunArtifactStore(destination)
    manifest = store.layout.load_manifest()
    manifest.update({"schema": "run-layout/1", "run_name": destination.name, "contract_revision": CONTRACT_REVISION})
    migration_source = str(_read_json(store.path_for("run.json")).get("migration_source") or "")
    if migration_source:
        manifest["migration_source"] = migration_source
    artifacts = manifest.setdefault("artifacts", {})
    roots = [
        destination / "README.md",
        destination / "inputs",
        destination / "case",
        destination / "results" / "v1",
        destination / ".evidence" / "v1",
        destination / ".evidence" / "reviews",
        destination / ".evidence" / "logs",
        destination / ".evidence" / "checkpoints",
    ]
    for root in roots:
        if not root.exists():
            continue
        paths = [root] if root.is_file() else sorted(path for path in root.rglob("*") if path.is_file())
        for path in paths:
            relative = path.relative_to(destination).as_posix()
            suffix = path.suffix.lower()
            kind = "figure" if suffix in {".png", ".pdf", ".svg", ".jpg", ".jpeg", ".tif", ".tiff"} else "data" if suffix in {".h5", ".npz", ".csv"} else "report" if suffix in {".json", ".md"} else "log"
            artifacts[relative] = {
                "kind": kind,
                "step": _artifact_step(relative),
                "result_version": "v1",
                "path": relative,
                "sha256": _sha256_file(path),
                "producer": "migrate_run",
                "sources": [migration_source],
                "inspected": False,
                "supersedes": None,
            }
    for path in (destination / ".evidence").iterdir():
        if not path.is_file() or path.name in {"manifest.json", "current.json"}:
            continue
        relative = path.relative_to(destination).as_posix()
        artifacts[relative] = {
            "kind": "report",
            "step": _artifact_step(relative),
            "result_version": "v1",
            "path": relative,
            "sha256": _sha256_file(path),
            "producer": "migrate_run",
            "sources": [migration_source],
            "inspected": False,
            "supersedes": None,
        }
    manifest["current"] = {"result_version": "v1", **({"case_path": case_rel} if case_rel else {}), **({"dat_path": dat_rel} if dat_rel else {})}
    store.layout.write_manifest(manifest)


def migrate_run(source: Path, destination: Path, *, case: str | None = None, dat: str | None = None) -> dict[str, Any]:
    source = source.expanduser().resolve()
    destination = destination.expanduser().resolve()
    if not source.is_dir():
        raise NotADirectoryError(f"source run does not exist: {source}")
    if destination.exists():
        raise FileExistsError(f"destination already exists: {destination}")
    try:
        destination.relative_to(source)
    except ValueError:
        pass
    else:
        raise ValueError("destination must not be inside the read-only source run")
    layout = _source_layout(source)
    source_run_path = layout["control"] / "run.json"
    source_run = _read_json(source_run_path)
    for required in ("gates.json", "outputs.json"):
        if not (layout["control"] / required).is_file():
            raise FileNotFoundError(f"legacy run is missing {required}: {layout['control'] / required}")
    source_revision = int(source_run.get("contract_revision") or 0)
    if source_revision >= CONTRACT_REVISION:
        raise ValueError(f"source contract_revision {source_revision} is already current; migration is only for legacy runs")
    if source_run.get("child_runs"):
        raise ValueError("study runs with child_runs must be migrated child-by-child before the parent")
    if source_run.get("mode") not in default_contract().mode_floors:
        raise ValueError(f"unknown source mode: {source_run.get('mode')!r}")
    input_specs = _input_specs(source, source_run)
    case_path, dat_path = _case_data_pair(source, source_run, case, dat)
    source_hash = _sha256_file(source_run_path)
    now = _utc_now()
    contract = default_contract()
    premises = {pid: source_run.get("premises", {}).get(pid) for pid in contract.premises}
    declared_set = set(source_run.get("gates_declared") or []) | set(required_gates(source_run["mode"], premises, contract))
    unknown = declared_set - set(contract.gates)
    if unknown:
        raise ValueError(f"source declares unknown gates: {sorted(unknown)}")
    declared = [name for name in contract.dependency_order if name in declared_set]

    destination.parent.mkdir(parents=True, exist_ok=True)
    init_run(
        destination,
        mode=source_run["mode"],
        tier=source_run.get("risk_tier"),
        run_id=destination.name,
        decision=str(source_run.get("objective", {}).get("decision") or "Migrated legacy run"),
        deliverables=source_run.get("objective", {}).get("deliverables"),
        time_model=source_run.get("physics", {}).get("time", "steady"),
        with_reviews=layout["reviews"].is_dir(),
        inputs=input_specs,
    )
    copied = _copy_legacy_artifacts(source, destination, layout, case_path, dat_path)
    store = RunArtifactStore(destination)
    migrated_inputs = _read_json(store.path_for("run.json"))["inputs"]

    case_rel = dat_rel = None
    if case_path is not None and dat_path is not None:
        case_target = destination / "case" / case_path.name
        dat_target = destination / "case" / dat_path.name
        shutil.copy2(case_path, case_target)
        shutil.copy2(dat_path, dat_target)
        case_rel, dat_rel = case_target.relative_to(destination).as_posix(), dat_target.relative_to(destination).as_posix()
        store.layout.write_current("v1", case_path=case_rel, dat_path=dat_rel)

    run_doc = json.loads(json.dumps(source_run))
    run_doc.update(
        {
            "schema_version": 4,
            "run_id": destination.name,
            "contract_revision": CONTRACT_REVISION,
            "steps_sha256": hashlib.sha256(STEPS_PATH.read_bytes()).hexdigest(),
            "steps": [step._asdict() for step in contract.steps.values()],
            "premises": premises,
            "gates_declared": declared,
            "inputs": migrated_inputs,
            "status": "framed",
            "conclusion_level": "unverified",
            "migrated_utc": now,
            "migration_source": str(source),
            "migration_source_sha256": source_hash,
        }
    )
    authorization = run_doc.get("authorization") if isinstance(run_doc.get("authorization"), dict) else {}
    authorization.pop("grant", None)
    run_doc["authorization"] = authorization
    store.write_json("run.json", run_doc)
    store.write_json("gates.json", _reset_gates(source_run, declared, contract, now))
    store.write_json("outputs.json", _reset_outputs(_read_json(layout["control"] / "outputs.json")))
    resource_path = layout["control"] / "resource_status.json"
    if resource_path.is_file():
        store.write_json("resource_status.json", _read_json(resource_path))
    _append_migration_event(destination, layout["control"] / "events.jsonl", now, source)

    proc = subprocess.run(
        [sys.executable, str(VALIDATE_RUN), str(destination), "--check-inputs"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    try:
        report = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"migrated run validation produced invalid JSON: {proc.stdout[-1000:]}") from exc
    structural = report.get("structural_problems") if isinstance(report, dict) else None
    validation = {
        "exit_code": proc.returncode,
        "closure_status": report.get("status") if isinstance(report, dict) else None,
        "structural_problem_count": len(structural) if isinstance(structural, list) else -1,
        "migration_source": str(source),
        "checked_utc": now,
    }
    store.write_json("validation_receipt.json", validation)
    migration_receipt = {
        "schema_version": 1,
        "source_run": str(source),
        "source_run_sha256": source_hash,
        "destination_run": str(destination),
        "source_contract_revision": source_revision,
        "contract_revision": CONTRACT_REVISION,
        "migrated_utc": now,
        "copied": copied,
        "inputs_recorded": len(migrated_inputs),
        "case_path": case_rel,
        "dat_path": dat_rel,
        "signoff_reset": True,
        "validation": validation,
    }
    store.write_json("raw/migration.json", migration_receipt)
    write_human_summary(destination)
    upsert_run_index(destination.parent, destination)
    _register_manifest(destination, case_rel, dat_rel)
    if validation["structural_problem_count"] != 0:
        raise RuntimeError(f"migrated run has {validation['structural_problem_count']} structural problems; inspect {destination}")
    return {
        "status": "ok",
        "source_run": str(source),
        "destination_run": str(destination),
        "source_contract_revision": source_revision,
        "contract_revision": CONTRACT_REVISION,
        "inputs_recorded": len(migrated_inputs),
        "case_path": case_rel,
        "dat_path": dat_rel,
        "validation": validation,
        "migration_receipt": str(destination / ".evidence" / "v1" / "receipts" / "migration.json"),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Migrate a legacy run into a new revision-4 run.")
    parser.add_argument("source", type=Path)
    parser.add_argument("--dest", type=Path, required=True)
    parser.add_argument("--case", default=None, help="current case file for the migrated Human View")
    parser.add_argument("--dat", default=None, help="current data file paired with --case")
    args = parser.parse_args(argv)
    try:
        result = migrate_run(args.source, args.dest, case=args.case, dat=args.dat)
    except (ValueError, FileExistsError, FileNotFoundError, NotADirectoryError, OSError, RuntimeError) as exc:
        print(json.dumps({"status": "error", "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
