"""Aggregate L0-L2 preflight checks into one fail-fast evidence bundle."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from .evidence_io import RunArtifactStore, resolve_run_dir
from .mesh_audit import audit_mesh_h5
from .operating_point import convert_and_crosscheck
from .physics_oracle import run_oracle
from .pitfalls import match_text
from .preflight import probe_resources
from .step_audit import audit_step_file

PREFLIGHT_BUNDLE_REL = "derived/preflight_bundle.json"
_PASS_STATUSES = {"CONSISTENT", "EVIDENCE-COMPLETE", "ok"}
_WARN_STATUSES = {"WARN", "UNKNOWN"}


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _blocker(check: str, code: str, message: str, gate: str) -> dict[str, str]:
    return {"check": check, "code": code, "message": message, "gate": gate}


def _fill_abort_limits(store: RunArtifactStore, resources: dict[str, Any]) -> bool:
    """Add measured abort limits only when run.json has no abort policy yet."""
    run_path = store.path_for("run.json")
    if not run_path.is_file() or run_path.is_symlink():
        return False
    try:
        run = json.loads(run_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(run, dict):
        return False
    limits = run.get("limits")
    if not isinstance(limits, dict) or limits.get("abort"):
        return False
    recommended = resources.get("recommended_abort_limits")
    if not isinstance(recommended, list) or not recommended:
        return False
    valid = [
        item
        for item in recommended
        if isinstance(item, dict)
        and item.get("metric") in {"memory", "commit", "disk"}
        and isinstance(item.get("threshold"), (int, float))
        and not isinstance(item.get("threshold"), bool)
        and float(item["threshold"]) > 0.0
        and isinstance(item.get("units"), str)
        and bool(item["units"].strip())
        and isinstance(item.get("action"), str)
        and bool(item["action"].strip())
    ]
    if not valid:
        return False
    limits["abort"] = valid
    store.write_json("run.json", run)
    return True


def run_preflight_bundle(
    run_dir: str | Path,
    *,
    operating_point_kwargs: dict[str, Any] | None = None,
    step_path: str | Path | None = None,
    mesh_h5_path: str | Path | None = None,
    oracle_spec: dict[str, Any] | None = None,
    pitfalls_text: str | None = None,
    preflight_kwargs: dict[str, Any] | None = None,
    cleaned_step_path: str | Path | None = None,
) -> dict[str, Any]:
    """Run requested L0-L2 checks, persist strict JSON, and fail closed on blockers."""
    base = resolve_run_dir(run_dir)
    store = RunArtifactStore(base)
    checks: dict[str, Any] = {}
    blockers: list[dict[str, str]] = []

    def record(name: str, fn: Any, gate: str) -> dict[str, Any] | None:
        try:
            value = fn()
        except Exception as exc:
            value = {"status": "FAIL", "error": f"{type(exc).__name__}: {exc}"}
            blockers.append(
                _blocker(name, "preflight.check-error", value["error"], gate)
            )
        checks[name] = value
        return value if isinstance(value, dict) else None

    if operating_point_kwargs is not None:
        report = record(
            "operating_point",
            lambda: convert_and_crosscheck(**dict(operating_point_kwargs)).to_dict(),
            "inputs",
        )
        if report is not None and report.get("status") == "CONFLICT":
            blockers.append(
                _blocker(
                    "operating_point",
                    "preflight.operating-point-conflict",
                    "Redundant operating-point inputs conflict.",
                    "inputs",
                )
            )

    if step_path is not None:
        report = record("step_audit", lambda: audit_step_file(step_path).to_dict(), "mesh")
        if report is not None:
            if report.get("verdict") == "FAIL":
                blockers.append(
                    _blocker(
                        "step_audit",
                        "preflight.step-failed",
                        "STEP structural audit failed.",
                        "mesh",
                    )
                )
            if report.get("non_ascii_line_count", 0) > 0:
                cleaned: dict[str, Any] | None = None
                if cleaned_step_path is not None:
                    cleaned = record(
                        "cleaned_step",
                        lambda: audit_step_file(cleaned_step_path).to_dict(),
                        "mesh",
                    )
                topology_match = bool(
                    cleaned
                    and cleaned.get("non_ascii_line_count") == 0
                    and cleaned.get("topology_counts") == report.get("topology_counts")
                )
                report["cleaned_step"] = {
                    "path": str(Path(cleaned_step_path).expanduser().resolve())
                    if cleaned_step_path is not None
                    else None,
                    "topology_match": topology_match,
                    "audit": cleaned,
                }
                if not topology_match:
                    blockers.append(
                        _blocker(
                            "step_audit",
                            "preflight.step-non-ascii",
                            "Non-ASCII STEP requires a cleaned copy with matching topology.",
                            "mesh",
                        )
                    )

    if mesh_h5_path is not None:
        report = record("mesh_h5", lambda: audit_mesh_h5(mesh_h5_path), "mesh")
        if report is not None:
            if report.get("status") != "ok":
                blockers.append(
                    _blocker(
                        "mesh_h5",
                        "preflight.mesh-h5-failed",
                        str(report.get("message") or "HDF5 mesh audit did not succeed."),
                        "mesh",
                    )
                )
            if report.get("garbled_names"):
                blockers.append(
                    _blocker(
                        "mesh_h5",
                        "preflight.mesh-garbled-names",
                        f"Garbled mesh zone names: {report['garbled_names']}",
                        "mesh",
                    )
                )

    if oracle_spec is not None:
        report = record("physics_oracle", lambda: run_oracle(dict(oracle_spec)), "baseline_audit")
        if report is not None and report.get("status") == "FAIL":
            blockers.append(
                _blocker(
                    "physics_oracle",
                    "preflight.physics-oracle-failed",
                    "Physics oracle reported FAIL.",
                    "baseline_audit",
                )
            )

    if pitfalls_text is not None:
        record("pitfalls", lambda: {"status": "EVIDENCE-COMPLETE", "matches": match_text(pitfalls_text)}, "baseline_audit")

    if preflight_kwargs is not None:
        kwargs = {"target_dir": base, **dict(preflight_kwargs)}
        report = record("preflight_resources", lambda: probe_resources(**kwargs).to_dict(), "resource_capacity")
        if report is not None:
            if report.get("verdict") == "FAIL":
                blockers.append(
                    _blocker(
                        "preflight_resources",
                        "preflight.resources-failed",
                        "; ".join(report.get("reasons") or ["Resource preflight failed."]),
                        "resource_capacity",
                    )
                )
            _fill_abort_limits(store, report)

    statuses = {
        str(value.get("status", value.get("verdict", "UNKNOWN")))
        for value in checks.values()
        if isinstance(value, dict)
    }
    if blockers:
        overall = "FAIL"
    elif not checks or statuses & _WARN_STATUSES or not statuses <= _PASS_STATUSES:
        overall = "WARN"
    else:
        overall = "EVIDENCE-COMPLETE"
    bundle = {
        "observed_utc": _utc_now(),
        "overall_status": overall,
        "checks": checks,
        "blockers": blockers,
    }
    store.write_derived("preflight_bundle.json", bundle)
    return bundle


__all__ = ["PREFLIGHT_BUNDLE_REL", "run_preflight_bundle"]
