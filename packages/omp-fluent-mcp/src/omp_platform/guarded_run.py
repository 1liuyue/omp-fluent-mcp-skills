"""Mandatory-gate Python runtime wrapper for Ansys Fluent simulations (fluent-sim-flow v4).

Builds directly on omp_platform.checks.init_run and omp_platform.checks.validate_run
so every run directory satisfies schema-v4 evidence closure without hand-written boilerplate:
  - Initializes run.json / gates.json / outputs.json / events.jsonl via init_run.py
  - Derives limits.abort from measured commit headroom, and records the basis it used
  - Reads the pinned local runtime profile and records profile id/fingerprint, or stays
    unverified and refuses mutations (fail-closed, never "verified" by assumption)
  - Records the capability inventory from real probe calls, never from import names
  - Records every solver mutation with before/after get_state() readback; a setter error
    or readback mismatch is logged as failed and raised, never summarized as applied
  - Auto-closes conservation (derived/fluxes.json), wall y+ (derived/wall_resolution.json),
    and convergence (derived/convergence_check.json + derived/series.json) on exit
  - Runs validate_run.py --check-inputs as an unskippable exit gate. Exit 0 is mandatory
    before closure; exit 3 (UNCLOSED) is a handover that a named approver must still sign.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import time
from typing import Any, Callable

import numpy as np

from .case_reader_fast import inspect_case_fast
from .convergence_verdict import evaluate_live_convergence
from .evidence_io import RunArtifactStore, run_transaction
from .gate_evaluator import overall_verdict, preflight_resolution, write_run_gates
from .verdicts import EVIDENCE_COMPLETE, FAIL, FAIL_ACCEPTED, PASS, UNKNOWN
from .yplus_audit import audit_yplus_arrays

_PKG_DIR = Path(__file__).resolve().parent
SKILL_SCRIPTS = _PKG_DIR / "checks"
VALIDATE_RUN_PY = SKILL_SCRIPTS / "validate_run.py"
_DEFAULT_PROFILE_MANIFEST = (
    Path(os.environ["OMP_PYFLUENT_PROFILE_MANIFEST"])
    if os.environ.get("OMP_PYFLUENT_PROFILE_MANIFEST")
    else Path.cwd() / ".omp" / "runtime" / "pyfluent-profiles" / "v242-sp0" / "profile-manifest.json"
)
PROFILE_MANIFEST = _DEFAULT_PROFILE_MANIFEST

EXIT_OK = 0
EXIT_UNCLOSED = 3

# Capabilities the declared solver gates need, each proven by one real call.
REQUIRED_CAPABILITIES = (
    "read_case_data",
    "settings",
    "iterate",
    "compute_boundary_flux",
    "get_field_data",
    "get_monitors",
)


@dataclass(frozen=True)
class RunLimits:
    """Work bounds, acceptance thresholds, and the abort policy frozen before the run."""

    processor_count: int = 4
    max_iterations: int = 50
    mass_imbalance_limit_pct: float = 0.1
    continuity_target: float = 1.0e-3
    abort_floor_gb: float = 2.0
    abort_commit_fraction: float = 0.25

    def __post_init__(self) -> None:
        checks = {
            "processor_count": (self.processor_count >= 1, "must be >= 1"),
            "max_iterations": (self.max_iterations >= 1, "must be >= 1"),
            "mass_imbalance_limit_pct": (
                self.mass_imbalance_limit_pct > 0.0,
                "must be > 0",
            ),
            "continuity_target": (self.continuity_target > 0.0, "must be > 0"),
            "abort_floor_gb": (self.abort_floor_gb > 0.0, "must be > 0"),
            "abort_commit_fraction": (
                0.0 < self.abort_commit_fraction <= 1.0,
                "must be in (0, 1]",
            ),
        }
        for name, (ok, hint) in checks.items():
            if not ok:
                raise ValueError(f"RunLimits.{name} {hint}; got {getattr(self, name)!r}")


@dataclass(frozen=True)
class _ProfileState:
    """Outcome of reading the pinned local runtime profile."""

    status: str
    profile_id: str | None
    fingerprint: str | None
    product_version: str | None
    service_pack: int | None
    build_id: str | None
    ansys_root: str | None
    official_support: str | None
    mutations_allowed: bool
    detail: str


class GateValidationError(RuntimeError):
    """Raised when validate_run.py rejects a run directory's evidence closure."""


class MutationError(RuntimeError):
    """Raised when a solver mutation errored or failed its readback check."""

    def __init__(
        self,
        message: str,
        *,
        target: str,
        step_id: str | None = None,
        recovery_route: str | None = None,
        missing_evidence: list[str] | None = None,
    ) -> None:
        super().__init__(message)
        self.target = target
        self.step_id = step_id
        self.recovery_route = recovery_route
        self.missing_evidence = list(missing_evidence or [])


from ._primitives import sha256_file as _sha256_file, utc_now as _utc_now


def _host_stats() -> dict[str, Any]:
    """Read host RAM / commit / disk bytes without third-party dependencies."""
    ram_total = None
    ram_avail = None
    commit_limit = None
    commit_avail = None
    try:
        import ctypes

        class _MemStat(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        stat = _MemStat()
        stat.dwLength = ctypes.sizeof(_MemStat)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
            ram_total = int(stat.ullTotalPhys)
            ram_avail = int(stat.ullAvailPhys)
            commit_limit = int(stat.ullTotalPageFile)
            commit_avail = int(stat.ullAvailPageFile)
    except Exception:
        pass
    disk_free = None
    try:
        disk_free = int(shutil.disk_usage(Path.cwd()).free)
    except Exception:
        pass
    return {
        "os": f"{platform.system()} {platform.release()}",
        "cpu_count": int(os.cpu_count() or 1),
        "ram_total_bytes": ram_total,
        "ram_avail_bytes": ram_avail,
        "commit_limit_bytes": commit_limit,
        "commit_available_bytes": commit_avail,
        "free_disk_bytes": disk_free,
    }


def _abort_rule(host: dict[str, Any], limits: RunLimits) -> dict[str, Any]:
    """Measured abort threshold: floor, or a fraction of the commit headroom just measured."""
    available = host.get("commit_available_bytes")
    floor_gb = float(limits.abort_floor_gb)
    if isinstance(available, int) and available > 0:
        measured_gb = available / 1_000_000_000.0 * limits.abort_commit_fraction
        threshold_gb = round(max(floor_gb, measured_gb), 2)
        basis = (
            f"max(floor {floor_gb} GB, {limits.abort_commit_fraction:.2f} x "
            f"measured commit available {available / 1_000_000_000.0:.2f} GB)"
        )
    else:
        threshold_gb = floor_gb
        basis = (
            f"floor {floor_gb} GB only: CommitAvailable unreadable at preflight, "
            "so no measured headroom was available to scale it"
        )
    return {
        "metric": "memory",
        "threshold": threshold_gb,
        "units": "GB",
        "action": "abort_and_checkpoint",
        "basis": basis,
        "measured_commit_available_bytes": available,
    }


def _load_profile_manifest(path: Path) -> _ProfileState:
    """Read the pinned local profile and re-hash its artifacts; never infer the route."""
    if not path.is_file():
        return _ProfileState(
            "missing", None, None, None, None, None, None, None, False,
            f"profile manifest absent: {path}",
        )
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return _ProfileState(
            "unreadable", None, None, None, None, None, None, None, False,
            f"profile manifest unreadable: {type(exc).__name__}: {exc}",
        )
    if not isinstance(doc, dict):
        return _ProfileState(
            "unreadable", None, None, None, None, None, None, None, False,
            "profile manifest is not a JSON object",
        )

    source = doc.get("source") if isinstance(doc.get("source"), dict) else {}
    profile_id = doc.get("profile_id") if isinstance(doc.get("profile_id"), str) else None
    fingerprint_block = doc.get("fingerprint") if isinstance(doc.get("fingerprint"), dict) else {}
    fingerprint = (
        fingerprint_block.get("profile")
        if isinstance(fingerprint_block.get("profile"), str)
        else None
    )
    artifacts = doc.get("artifacts") if isinstance(doc.get("artifacts"), dict) else {}
    artifact_digests = (
        fingerprint_block.get("artifacts")
        if isinstance(fingerprint_block.get("artifacts"), dict)
        else {}
    )
    service_pack = source.get("service_pack")
    service_pack = service_pack if isinstance(service_pack, int) else None
    build_id = source.get("build_id") if isinstance(source.get("build_id"), str) else None
    ansys_root = source.get("ansys_root") if isinstance(source.get("ansys_root"), str) else None
    product_version = (
        source.get("product_version") if isinstance(source.get("product_version"), str) else None
    )
    limitations = doc.get("limitations") if isinstance(doc.get("limitations"), list) else []
    official_support = "unsupported" if service_pack is not None and service_pack < 5 else None
    if official_support is None and any(
        isinstance(item, str) and "support floor" in item.lower() for item in limitations
    ):
        official_support = "unsupported"

    verification = doc.get("verification") if isinstance(doc.get("verification"), dict) else {}
    failed_checks = sorted(
        str(name) for name, value in verification.items() if str(value).upper() != PASS
    )
    drift: list[str] = []
    for role, digest in sorted(artifact_digests.items()):
        rel = artifacts.get(role)
        if not isinstance(rel, str):
            drift.append(f"{role}:not-declared")
            continue
        target = path.parent / rel
        if not target.is_file():
            drift.append(f"{role}:missing")
        elif _sha256_file(target) != str(digest):
            drift.append(f"{role}:hash-mismatch")

    common = (profile_id, fingerprint, product_version, service_pack, build_id, ansys_root, official_support)
    if failed_checks:
        return _ProfileState(
            "unverified", *common, False,
            f"profile verification not PASS for: {', '.join(failed_checks)}",
        )
    if drift:
        return _ProfileState(
            "stale", *common, False,
            f"profile artifacts no longer match the recorded fingerprint: {', '.join(drift)}",
        )
    if profile_id is None or fingerprint is None:
        return _ProfileState(
            "unverified", *common, False,
            "profile manifest has no profile_id or fingerprint.profile",
        )
    return _ProfileState(
        "verified", *common, bool(doc.get("mutations_allowed", False)),
        f"profile {profile_id} artifacts re-hashed against fingerprint",
    )


class GuardedFluentRun:
    """Context manager enforcing fluent-sim-flow schema-v4 gates & validate_run.py closure."""

    def __init__(
        self,
        run_dir: str | Path,
        *,
        mode: str = "resume",
        decision: str,
        inputs: dict[str, str | Path],
        wall_treatment: str = "sst_auto",
        limits: RunLimits | None = None,
        strict_validate: bool = True,
        profile_manifest: str | Path | None = None,
        enforce_preflight: bool = True,
        grantor: str | None = None,
        grant_scope: str = "read-only",
    ) -> None:
        self.run_dir = Path(run_dir).resolve()
        self.derived_dir = self.run_dir / "derived"
        self.raw_dir = self.run_dir / "raw"
        self.mode = str(mode)
        self.decision = str(decision)
        self.inputs_map = {k: Path(v).resolve() for k, v in inputs.items()}
        self.wall_treatment = wall_treatment
        self.limits = limits or RunLimits()
        self.strict_validate = bool(strict_validate)
        self.enforce_preflight = bool(enforce_preflight)
        self.grantor = grantor
        self.grant_scope = str(grant_scope)
        self.profile_manifest = (
            Path(profile_manifest).resolve() if profile_manifest is not None else PROFILE_MANIFEST
        )

        self.solver: Any = None
        self._owned_session = False
        self._seq = 1  # seq=1 is written by init_run()
        self._events_path = self.run_dir / "events.jsonl"
        self._t0 = time.perf_counter()

        self._profile: _ProfileState = _ProfileState(
            "unread", None, None, None, None, None, None, None, False, "not read yet"
        )
        self._abort: dict[str, Any] = {}
        self._probes: list[dict[str, Any]] = []
        self._declared_gates: list[str] = []
        self._initialized = False
        self._baseline_done = False
        self._mesh_done = False
        self._mesh_complete = False
        self._mesh_reason = "no mesh readback was recorded in this run"
        self._conservation_done = False
        self._wall_yplus_done = False
        self._convergence_done = False
        self._saved_outputs: list[dict[str, Any]] = []
        self._inlet_zones: list[str] = []
        self._outlet_zones: list[str] = []
        self._wall_zones: list[str] = []
        self._residual_rows: list[dict[str, float]] = []
        self._flux_summary: dict[str, Any] = {}
        self._wall_summary: dict[str, Any] = {}
        self._convergence_summary: dict[str, Any] = {}
        self._validation_result: dict[str, Any] = {}
        self._active_grant_id: str | None = None
        self._iteration_cursor = 0
        self._store: RunArtifactStore | None = None

    def __enter__(self) -> "GuardedFluentRun":
        from .checks.gate_table import default_contract, required_gates
        from .checks.init_run import init_run

        input_specs = [f"{role}={path}" for role, path in self.inputs_map.items()]
        init_run(
            self.run_dir,
            mode=self.mode,
            decision=self.decision,
            deliverables=["gate report", "wall_resolution.json", "fluxes.json", "convergence_check.json"],
            time_model="steady",
            with_reviews=True,
            inputs=input_specs,
        )
        self._store = RunArtifactStore(self.run_dir)
        self.layout = self._store.layout
        self.derived_dir = self.layout.version_dir() / ("derived" if self.layout.legacy else "evidence")
        self.raw_dir = self.layout.version_dir() / ("raw" if self.layout.legacy else "receipts")
        self._events_path = self.layout.control_path("events.jsonl")
        if self.grantor is not None:
            from .permission_grant import create_grant
            create_grant(self.run_dir, grantor=self.grantor, scope=self.grant_scope)

        # Read the pinned profile and measure host headroom; a missing profile or
        # unreadable commit leaves the run unverified instead of guessing either one.
        self._profile = _load_profile_manifest(self.profile_manifest)
        now = _utc_now()
        host = _host_stats()
        self._abort = _abort_rule(host, self.limits)
        license_endpoint = os.environ.get("ANSYSLMD_LICENSE_FILE")
        self._resource_ok = isinstance(host.get("commit_available_bytes"), int)
        res_status = {
            "observed_utc": now,
            "layer": "host",
            "decision": "continue" if self._resource_ok else "block",
            "probe": {
                "result": PASS if host.get("ram_total_bytes") is not None else UNKNOWN,
                "method": "GlobalMemoryStatusEx",
            },
            "host": {
                "ram_total_bytes": host["ram_total_bytes"],
                "ram_avail_bytes": host["ram_avail_bytes"],
                "commit_limit_bytes": host["commit_limit_bytes"],
                "commit_available_bytes": host["commit_available_bytes"],
                "free_disk_bytes": host["free_disk_bytes"],
            },
            "processes": [{"role": "solver", "owned": True}],
            "licenses": [
                {
                    "endpoint": license_endpoint or None,
                    "endpoint_source": "env:ANSYSLMD_LICENSE_FILE" if license_endpoint else "unset",
                    "status": "pending" if license_endpoint else "unset",
                }
            ],
            "abort_rule": self._abort,
        }
        self._store.write_json("resource_status.json", res_status)

        # Enrich run.json with resolved premises, limits, environment, adapters, metrics & criteria
        run_path = self._store.path_for("run.json")
        run_obj = json.loads(run_path.read_text(encoding="utf-8"))
        premises = dict(run_obj["premises"])
        premises.update(
            {
                "resource": True,
                "compatibility": False,
                "mesh": True,
                "solver_run": self.mode in ("resume", "fresh-solve"),
                "iteration_or_time_step": self.mode in ("resume", "fresh-solve"),
                "conserved_transport": True,
                "near_wall_dependence": True,
                "numerical_claim": False,
                "transient_quantitative": False,
                "statistic": False,
                "discretization_claim": False,
                "multi_run": False,
                "figures": False,
            }
        )
        contract = default_contract()
        req = required_gates(self.mode, premises, contract)
        ordered = [gid for gid in contract.dependency_order if gid in req]

        run_obj["premises"] = premises
        run_obj["gates_declared"] = ordered
        self._declared_gates = list(ordered)
        run_obj["authorization"]["exit_permission"] = True
        run_obj["physics"] = {"time": "steady", "models": ["k-omega-sst"], "phases": ["single-phase"]}
        run_obj["limits"] = {
            "cores": self.limits.processor_count,
            "max_iterations": self.limits.max_iterations,
            "max_time_steps": 0,
            "checkpoint_every": self.limits.max_iterations,
            "abort": [dict(self._abort)],
        }
        client_ver = "unknown"
        try:
            import ansys.fluent.core as _pfc
            client_ver = str(getattr(_pfc, "__version__", "unknown"))
        except Exception:
            pass
        profile = self._profile
        verified = profile.status == "verified"
        run_obj["environment"] = {
            "solver": {
                "product_version": profile.product_version,
                "service_pack": None if profile.service_pack is None else f"SP{profile.service_pack}",
                "build_id": profile.build_id,
            },
            "client": {"name": "ansys-fluent-core", "version": client_ver},
            "compatibility": {
                "verdict": "experimental-controlled" if verified else "unverified",
                "official_support": profile.official_support,
                "runtime_compatibility": (
                    "profile-artifacts-verified" if verified else "unverified"
                ),
                "runtime_line": (
                    f"profile:{profile.profile_id}" if verified else "pyfluent-direct-unverified"
                ),
                "mutations_allowed": bool(verified and profile.mutations_allowed),
                "official_support_source": "profile-manifest.limitations" if profile.official_support else None,
                "route_basis": profile.detail,
            },
            "profile": {
                "id": profile.profile_id if verified else None,
                "fingerprint": profile.fingerprint if verified else None,
            },
            "host": {
                "os": host["os"],
                "cpu_count": host["cpu_count"],
                "ram_total_bytes": host["ram_total_bytes"],
                "commit_limit_bytes": host["commit_limit_bytes"],
                "free_disk_bytes": host["free_disk_bytes"],
            },
            "schema_version": profile.product_version,
            "schema_service_pack": profile.service_pack,
            "schema_service_pack_source": (
                "profile-manifest.source" if profile.service_pack is not None else None
            ),
            "schema_service_pack_evidence": (
                str(self.profile_manifest.relative_to(Path.cwd()))
                if profile.service_pack is not None and self.profile_manifest.is_relative_to(Path.cwd())
                else (str(self.profile_manifest) if profile.service_pack is not None else None)
            ),
            "session_evidence": "events.jsonl",
            "license_evidence": "resource_status.json",
        }
        # The adapter inventory is written by _flush_adapter_inventory() from real probe
        # calls; no route is registered before a capability has actually been probed.
        run_obj["adapters"] = []
        run_obj["metrics"] = [
            {"id": "mass_imbalance_rel", "name": "Relative net mass imbalance", "field": "mass-flow-rate", "entity": "inlet+outlet", "time": "steady", "units": "1", "location": "face", "averaging": "flux-sum", "reference_id": None},
            {"id": "continuity_residual", "name": "Scaled continuity residual", "field": "continuity", "entity": "domain", "time": "steady", "units": "1", "location": "volume", "averaging": "scaled-l1", "reference_id": None},
            {"id": "wall_yplus", "name": "Area-weighted wall y+", "field": "wall-yplus", "entity": "all_walls", "time": "steady", "units": "1", "location": "face", "averaging": "area-weighted", "reference_id": None},
        ]
        run_obj["criteria"] = [
            {
                "id": "crit_mass_balance",
                "metric_id": "mass_imbalance_rel",
                "operator": "<=",
                "threshold": self.limits.mass_imbalance_limit_pct / 100.0,
                "units": "1",
                "window_or_denominator": "total-inflow",
                "source": "Ansys Fluent steady convergence guidelines (< 0.1%)",
            },
            {
                "id": "crit_continuity",
                "metric_id": "continuity_residual",
                "operator": "<=",
                "threshold": self.limits.continuity_target,
                "units": "1",
                "window_or_denominator": "last-iteration",
                "source": "Predeclared residual target",
            },
        ]
        self._store.write_json("run.json", run_obj)
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        validation_err: Exception | None = None
        try:
            if exc_type is None and self.solver is not None:
                if not self._conservation_done and self._inlet_zones and self._outlet_zones:
                    self.audit_conservation(self._inlet_zones, self._outlet_zones)
                if not self._wall_yplus_done and self._wall_zones:
                    self.audit_wall_yplus(self._wall_zones, wall_treatment=self.wall_treatment)
                if not self._convergence_done:
                    self.audit_convergence()
                self._validation_result = self.finalize_and_validate()
        except Exception as err:
            validation_err = err
        finally:
            if self.solver is not None and self._owned_session:
                try:
                    self.solver.exit()
                    self._log_event(phase="cleanup", action="session_exit", target="solver", status="success", mutating=False, reason="owned session cleanup")
                except Exception as exit_exc:
                    self._log_event(phase="cleanup", action="session_exit", target="solver", status="failed", mutating=False, reason=str(exit_exc))
                self.solver = None
        if exc_type is None and validation_err is not None:
            raise validation_err

    def _log_event(
        self,
        *,
        phase: str,
        action: str,
        target: str,
        status: str,
        mutating: bool,
        reason: str = "",
        before: Any = None,
        after: Any = None,
        readback: str | None = None,
        checkpoint: str | None = None,
        at_iter: int | None = None,
    ) -> dict[str, Any]:
        from .solver_event_logger import next_event_seq

        with run_transaction(self.run_dir):
            self._seq = next_event_seq(self._events_path, floor=self._seq)
            rec: dict[str, Any] = {
                "utc": _utc_now(),
                "seq": self._seq,
                "phase": phase,
                "action": action,
                "target": str(target),
                "mutating": bool(mutating),
                "before": str(before) if before is not None else None,
                "after": str(after) if after is not None else None,
                "units": "",
                "reason": str(reason or self.decision),
                "validation": "passed",
                "readback": str(readback) if readback is not None else (str(after) if (mutating and status == "success") else None),
                "checkpoint": checkpoint,
                "status": status,
                "retry_of": None,
            }
            if at_iter is not None:
                rec["at_iter"] = int(at_iter)
            if self._active_grant_id:
                rec["grant_id"] = self._active_grant_id
            self._store.append_jsonl("events.jsonl", rec)
            return rec

    def _transaction_event(self, event: dict[str, Any]) -> None:
        """Relay one Approved Transaction event into this run's events.jsonl."""
        self._log_event(
            phase=str(event.get("phase", "execute")),
            action=str(event.get("action", "set_setting")),
            target=str(event.get("target", "")),
            status=str(event.get("status", "failed")),
            mutating=bool(event.get("mutating", False)),
            reason=str(event.get("reason", "")),
            before=event.get("before"),
            after=event.get("after"),
            readback=event.get("readback"),
            checkpoint=event.get("checkpoint"),
            at_iter=self._iteration_cursor,
        )

    def _record_probe(self, name: str, *, present: bool, detail: str) -> None:
        self._probes = [probe for probe in self._probes if probe["name"] != name]
        self._probes.append(
            {
                "name": name,
                "probed": True,
                "present": bool(present),
                "probed_utc": _utc_now(),
                "detail": detail[:300],
            }
        )

    def _probe_call(self, name: str, fn: Callable[[], Any], *, detail: str = "") -> Any:
        """Run one real call and record whether the capability is actually present.

        An exception is recorded as an absent capability and re-raised; nothing is
        inferred from an import name or a class attribute.
        """
        try:
            value = fn()
        except Exception as exc:
            self._record_probe(name, present=False, detail=f"{type(exc).__name__}: {exc}")
            raise
        self._record_probe(name, present=True, detail=detail or type(value).__name__)
        return value

    def _probe_present(self, name: str) -> bool:
        return any(probe["name"] == name and probe["present"] for probe in self._probes)

    def _mutations_allowed(self) -> bool:
        return bool(self._profile.mutations_allowed) and bool(self._resource_ok)

    def _require_license(self, target: str) -> None:
        path = self._store.path_for("resource_status.json")
        try:
            resource = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise MutationError(
                f"refusing to mutate {target}: license evidence is unavailable",
                target=target,
                step_id="execute_solve",
                recovery_route="rollback-checkpoint",
                missing_evidence=["resource_status.json"],
            ) from exc
        licenses = resource.get("licenses") if isinstance(resource, dict) else None
        if not isinstance(licenses, list) or not any(
            isinstance(item, dict) and item.get("active") is True and item.get("status") == "checked_out"
            for item in licenses
        ):
            raise MutationError(
                f"refusing to mutate {target}: no active checked-out license receipt",
                target=target,
                step_id="execute_solve",
                recovery_route="rollback-checkpoint",
                missing_evidence=["resource_status.json.licenses"],
            )

    def _require_setup_plausibility(self, target: str) -> None:
        from evidence_checks.setup_plausibility import assert_setup_allows_iteration
        try:
            assert_setup_allows_iteration(self.run_dir, resume=self.mode == "resume")
        except RuntimeError as exc:
            raise MutationError(
                str(exc),
                target=target,
                step_id="execute_solve",
                recovery_route="rollback-checkpoint",
                missing_evidence=["derived/setup_plausibility.json"],
            ) from exc

    def _require_mutations(self, target: str, *, step_id: str | None = None, capability: str | None = None) -> None:
        self._enforce_preflight(target)
        from .permission_grant import require_grant
        from .workflow_steps import StepRequirementError, require_step
        capability = capability or ("mesh-write" if self.mode == "mesh" else "fluent-write")
        step_id = step_id or ("audit_inputs" if self.mode == "mesh" else "validate_setup")
        try:
            require_step(self.run_dir, step_id, capability=capability)
        except StepRequirementError as exc:
            raise MutationError(
                str(exc),
                target=target,
                step_id=exc.step_id,
                recovery_route=exc.recovery_route,
                missing_evidence=exc.missing_evidence,
            ) from exc
        except PermissionError as exc:
            raise MutationError(
                str(exc),
                target=target,
                step_id=step_id,
                recovery_route="request-human",
                missing_evidence=["authorization.grant"],
            ) from exc
        try:
            grant = require_grant(self.run_dir, capability)
        except PermissionError as exc:
            raise MutationError(
                str(exc),
                target=target,
                step_id=step_id,
                recovery_route="request-human",
                missing_evidence=["authorization.grant"],
            ) from exc
        self._active_grant_id = str(grant.get("grant_id") or "") or None
        if self._mutations_allowed():
            return
        blockers = []
        if self._profile.status != "verified" or not self._profile.mutations_allowed:
            blockers.append(f"profile {self._profile.status}: {self._profile.detail}")
        if not self._resource_ok:
            blockers.append("commit headroom was not measurable at preflight")
        raise MutationError(
            f"refusing to mutate {target}: " + "; ".join(blockers),
            target=target,
            step_id=step_id or ("execute_solve" if "iterate" in target else "validate_setup"),
            recovery_route="return-L0",
            missing_evidence=["profile", "resource_status.json"],
        )

    def run_preflight(
        self,
        *,
        operating_point_kwargs: dict[str, Any] | None = None,
        step_path: str | Path | None = None,
        mesh_h5_path: str | Path | None = None,
        oracle_spec: dict[str, Any] | None = None,
        pitfalls_text: str | None = None,
        preflight_kwargs: dict[str, Any] | None = None,
        cleaned_step_path: str | Path | None = None,
    ) -> dict[str, Any]:
        """Aggregate L0-L2 checks into the run's fail-fast preflight bundle."""
        from .preflight_bundle import run_preflight_bundle

        result = run_preflight_bundle(
            self.run_dir,
            operating_point_kwargs=operating_point_kwargs,
            step_path=step_path,
            mesh_h5_path=mesh_h5_path,
            oracle_spec=oracle_spec,
            pitfalls_text=pitfalls_text,
            preflight_kwargs=preflight_kwargs,
            cleaned_step_path=cleaned_step_path,
        )
        self._log_event(
            phase="frame",
            action="run_preflight",
            target="derived/preflight_bundle.json",
            status="success" if result["overall_status"] != FAIL else "blocked",
            mutating=False,
            reason=f"preflight overall_status={result['overall_status']}",
        )
        return result

    def _enforce_preflight(self, target: str) -> None:
        if not self.enforce_preflight or self.mode not in {"mesh", "setup", "resume", "fresh-solve"}:
            return
        resolution = preflight_resolution(self.run_dir)
        if not resolution["present"] or resolution["overall_status"] != FAIL:
            return
        unresolved = resolution["unresolved_blockers"]
        if unresolved:
            reason = "; ".join(
                str(blocker.get("message") or blocker.get("code") or "preflight blocker")
                for blocker in unresolved
            )
            self._log_event(
                phase="execute",
                action="preflight_block",
                target=target,
                status="blocked",
                mutating=False,
                reason=reason,
            )
            raise MutationError(
                f"refusing to mutate {target}: preflight FAIL: {reason}",
                target=target,
                step_id="execute_solve" if "iterate" in target else "validate_setup",
                recovery_route="return-L0",
                missing_evidence=["derived/preflight_bundle.json"],
            )

    def attach_solver(self, solver: Any, *, owned: bool = False) -> Any:
        self.solver = solver
        self._owned_session = owned
        self._log_event(phase="baseline", action="session_ready", target="solver", status="success", mutating=False, reason=f"owned={owned}")
        return solver

    def checkpoint_adapter(self) -> Any:
        """Return a resilient-checkpoint adapter when this session supports one."""
        from .approved_transaction import checkpoint_adapter_for

        return checkpoint_adapter_for(self.solver)

    def launch_fluent(self, *, processor_count: int | None = None, precision: str = "double") -> Any:
        import ansys.fluent.core as pyfluent

        # The install root comes from the operator's environment or the pinned profile;
        # it is never guessed from a previous machine's layout.
        ansys_root = os.environ.get("AWP_ROOT242") or self._profile.ansys_root
        if not ansys_root or not Path(ansys_root).is_dir():
            raise RuntimeError(
                "cannot launch Fluent: AWP_ROOT242 is unset and the pinned profile did not "
                f"record a usable ansys_root (got {ansys_root!r}); set AWP_ROOT242 explicitly"
            )
        os.environ["AWP_ROOT242"] = ansys_root
        endpoint = os.environ.get("ANSYSLMD_LICENSE_FILE")
        if not endpoint:
            raise RuntimeError(
                "cannot launch Fluent: ANSYSLMD_LICENSE_FILE is unset; set it to your FlexNet license endpoint"
            )
        procs = int(processor_count or self.limits.processor_count)
        solver = pyfluent.launch_fluent(
            product_version=pyfluent.FluentVersion.v242,
            mode=pyfluent.FluentMode.SOLVER,
            precision=pyfluent.Precision.DOUBLE if precision == "double" else pyfluent.Precision.SINGLE,
            processor_count=procs,
            ui_mode=pyfluent.UIMode.NO_GUI,
            cwd=str(self.layout.control_path("logs")),
        )
        rs_path = self._store.path_for("resource_status.json")
        rs = json.loads(rs_path.read_text(encoding="utf-8"))
        rs["licenses"] = [
            {
                "endpoint": endpoint,
                "endpoint_source": "env:ANSYSLMD_LICENSE_FILE",
                "status": "checked_out",
                "active": bool(solver.is_active()),
            }
        ]
        rs["observed_utc"] = _utc_now()
        self._store.write_json("resource_status.json", rs)
        return self.attach_solver(solver, owned=True)

    def _mesh_record(
        self, cas: Path, h5_meta: dict[str, Any], evidence: dict[str, Any] | None
    ) -> dict[str, Any]:
        """Build derived/mesh.json from supplied readback; absent values stay null."""
        record: dict[str, Any] = {
            "observed_utc": _utc_now(),
            "source_case": str(cas),
            "h5_inventory": h5_meta,
            "local_sizing": False,
            "controls": [],
            "absent_controls": [],
            "boundary_layer": None,
            "quality": None,
            "evidence_source": None,
            "complete": False,
        }
        if evidence is None:
            record["rejected_reason"] = (
                "no mesh readback supplied; layer count, stair-step count and minimum "
                "orthogonal quality were not measured for this case"
            )
            return record

        source = evidence.get("source")
        boundary_layer = evidence.get("boundary_layer")
        minimum = evidence.get("min_orthogonal_quality")
        limit_source = evidence.get(
            "limit_source", "Ansys Fluent minimum orthogonal quality > 0.10"
        )
        problems: list[str] = []
        if not isinstance(source, str) or not source.strip():
            problems.append("evidence.source must name where the readback came from")
        if not isinstance(minimum, (int, float)) or not np.isfinite(float(minimum)):
            problems.append("min_orthogonal_quality must be a finite measured number")
        if problems:
            record["rejected_reason"] = "; ".join(problems)
            return record

        record["quality"] = {
            "metric": "minimum_orthogonal_quality",
            "minimum": float(minimum),
            "limit_source": str(limit_source),
        }
        record["evidence_source"] = str(source)

        if boundary_layer is None:
            record["rejected_reason"] = (
                "no boundary-layer readback was supplied (layer count, first-layer basis, "
                "stair-step count); the mesh gate stays open"
            )
            return record
        layers = boundary_layer.get("layers") if isinstance(boundary_layer, dict) else None
        basis = (
            boundary_layer.get("first_layer_basis") if isinstance(boundary_layer, dict) else None
        )
        stair = (
            boundary_layer.get("stair_step_locations")
            if isinstance(boundary_layer, dict)
            else None
        )
        if not isinstance(layers, int) or layers < 1:
            record["rejected_reason"] = "boundary_layer.layers must be a positive integer"
            return record
        if not isinstance(basis, str) or not basis.strip():
            record["rejected_reason"] = "boundary_layer.first_layer_basis must be a non-empty string"
            return record
        if stair is not None and (not isinstance(stair, int) or stair < 0):
            record["rejected_reason"] = (
                "boundary_layer.stair_step_locations must be a non-negative integer or null"
            )
            return record

        record["boundary_layer"] = {
            "layers": int(layers),
            "first_layer_basis": str(basis),
            "stair_step_locations": stair,
        }
        if stair is None:
            record["rejected_reason"] = (
                "stair-step locations were not reported by the mesh audit; the mesh gate "
                "stays open until that count is measured"
            )
            return record
        record["complete"] = True
        return record

    def load_case_data(
        self,
        case_path: str | Path,
        *,
        mesh_evidence: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        assert self.solver is not None
        cas = Path(case_path).resolve()
        self._probe_call(
            "read_case_data",
            lambda: self.solver.settings.file.read_case_data(
                file_name=str(cas).replace("\\", "/")
            ),
            detail=f"file.read_case_data <- {cas.name}",
        )

        bcs = self.solver.settings.setup.boundary_conditions
        self._inlet_zones = list(bcs.mass_flow_inlet.get_object_names())
        self._outlet_zones = list(bcs.pressure_outlet.get_object_names())
        self._wall_zones = list(bcs.wall.get_object_names())

        pv = self._probe_call(
            "settings",
            lambda: self.solver.settings.solution.methods.p_v_coupling.flow_scheme.get_state(),
            detail="solution.methods.p_v_coupling.flow_scheme.get_state",
        )
        disc = self.solver.settings.solution.methods.discretization_scheme.get_state()
        visc_model = self.solver.settings.setup.models.viscous.model.get_state()

        baseline = {
            "observed_utc": _utc_now(),
            "case_path": str(cas),
            "mode": self.mode,
            "initialization_executed": False,
            "field_route": "fields.field_data",
            "settings_source": "solver.settings",
            "zones": {"inlet": self._inlet_zones, "outlet": self._outlet_zones, "wall": self._wall_zones},
            "models": {"viscous": visc_model},
            "numerics": {"p_v_coupling": pv, "discretization": disc},
        }
        self._store.write_derived("baseline.json", baseline)
        self._baseline_done = True

        # Zero-license HDF5 structural inventory: cells/zones only, never quality or layers.
        h5_meta: dict[str, Any] = {}
        try:
            if cas.is_file() and cas.suffix.lower() == ".h5":
                h5_meta = inspect_case_fast(cas)
        except Exception as exc:
            h5_meta = {"inspect_error": str(exc)}

        mesh_rec = self._mesh_record(cas, h5_meta, mesh_evidence)
        self._store.write_derived("mesh.json", mesh_rec)
        self._mesh_done = True
        self._mesh_complete = bool(mesh_rec["complete"])
        self._mesh_reason = str(
            mesh_rec.get("rejected_reason") or "Mesh readback recorded with its source."
        )
        self._log_event(
            phase="baseline",
            action="load_case_data",
            target=cas.name,
            status="success",
            mutating=False,
            reason=(
                f"inlet={self._inlet_zones}, outlet={self._outlet_zones}, "
                f"walls={len(self._wall_zones)}; init_skipped=True; "
                f"mesh_complete={self._mesh_complete}"
            ),
        )
        return baseline

    def set_and_readback(
        self,
        node: Any,
        value: Any,
        *,
        target: str,
        reason: str,
        step_id: str | None = None,
        capability: str | None = None,
        idempotency_key: str | None = None,
    ) -> Any:
        from .approved_transaction import ApprovedTransaction, TransactionBlocked, TransactionFailed

        step_id = step_id or ("audit_inputs" if self.mode == "mesh" else "validate_setup")
        capability = capability or ("mesh-write" if self.mode == "mesh" else "fluent-write")
        self._require_mutations(target, step_id=step_id, capability=capability)
        transaction = ApprovedTransaction(
            self.run_dir,
            step_id=step_id,
            capability=capability,
            checkpoint_adapter=self.checkpoint_adapter(),
            event_sink=self._transaction_event,
        )
        try:
            result = transaction.execute(
                node,
                value,
                target=target,
                reason=reason,
                idempotency_key=idempotency_key,
            )
        except TransactionBlocked as exc:
            raise MutationError(
                str(exc),
                target=target,
                step_id=exc.step_id or step_id,
                recovery_route=exc.recovery_route,
                missing_evidence=exc.missing_evidence,
            ) from exc
        except TransactionFailed as exc:
            if exc.failure_kind == "write-error" and exc.original_error is not None:
                raise exc.original_error
            raise MutationError(
                str(exc),
                target=target,
                step_id=exc.step_id or step_id,
                recovery_route=exc.recovery_route,
                missing_evidence=exc.missing_evidence,
            ) from exc
        return result.after

    def resume_variant(
        self,
        project_dir_or_json: str | Path,
        pair_id: str,
        *,
        node: Any,
        value: Any,
        target: str,
        reason: str,
        iter_count: int = 0,
        idempotency_key: str | None = None,
        mesh_evidence: dict[str, Any] | None = None,
        verify_sha256: bool = True,
    ) -> dict[str, Any]:
        """Resume one verified Case/Data pair, apply one transactional change, and optionally iterate."""
        from .project_inputs import resolve_case_pair

        pair = resolve_case_pair(project_dir_or_json, pair_id, verify_sha256=verify_sha256)
        loaded = self.load_case_data(pair["case"]["path"], mesh_evidence=mesh_evidence)
        after = self.set_and_readback(
            node,
            value,
            target=target,
            reason=reason,
            step_id="execute_solve",
            capability="fluent-write",
            idempotency_key=idempotency_key,
        )
        rows = self.iterate(iter_count) if iter_count > 0 else []
        return {
            "pair": pair,
            "loaded": loaded,
            "after": after,
            "iterations": len(rows),
        }

    def iterate(self, iter_count: int) -> list[dict[str, float]]:
        assert self.solver is not None
        self._require_setup_plausibility("solution.run_calculation.iterate")
        self._require_mutations("solution.run_calculation.iterate", step_id="execute_solve", capability="fluent-write")
        self._require_license("solution.run_calculation.iterate")
        self._probe_call(
            "iterate",
            lambda: self.solver.settings.solution.run_calculation.iterate(
                iter_count=int(iter_count)
            ),
            detail=f"run_calculation.iterate(iter_count={int(iter_count)})",
        )
        self._log_event(
            phase="execute",
            action="iterate",
            target="solution.run_calculation.iterate",
            status="success",
            mutating=True,
            before="pre-segment",
            after=f"+{int(iter_count)} iters",
            reason=self.decision,
            readback=f"completed {int(iter_count)} iterations",
        )
        return self.audit_convergence()

    def _last_numerics_mutation_iter(self) -> int:
        """Return the iteration cursor of the last recorded non-iterate mutation."""
        path = self._events_path
        if not path.is_file():
            return 0
        cursor = 0
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return cursor
        for line in lines:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict) or not event.get("mutating") or event.get("action") == "iterate":
                continue
            value = event.get("at_iter", 0)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                cursor = value
        return cursor

    def audit_convergence(self) -> list[dict[str, Any]]:
        assert self.solver is not None
        iters, res_dict = self._probe_call(
            "get_monitors",
            lambda: self.solver.monitors.get_monitor_set_data(monitor_set_name="residual"),
            detail="monitors.get_monitor_set_data(monitor_set_name='residual')",
        )
        by_iteration: dict[int, dict[str, float]] = {}
        for idx, it_raw in enumerate(iters):
            row: dict[str, float] = {"iter": int(it_raw)}
            for key, values in res_dict.items():
                if idx < len(values):
                    row[str(key).replace("-", "_")] = float(values[idx])
            by_iteration[int(it_raw)] = row
        rows = [by_iteration[key] for key in sorted(by_iteration)]
        self._residual_rows = rows
        if rows:
            self._iteration_cursor = max(self._iteration_cursor, int(rows[-1]["iter"]))
        valid_from_iter = self._last_numerics_mutation_iter()

        if rows:
            buffer = io.StringIO()
            writer = csv.DictWriter(buffer, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
            self._store.write_text_atomic("convergence_history.csv", buffer.getvalue())

        transcripts = sorted(
            self.layout.control_path("logs").glob("fluent-*.trn"),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        verdict = evaluate_live_convergence(
            rows,
            valid_from_iter=valid_from_iter,
            continuity_target=self.limits.continuity_target,
            monitor_files=sorted(self.layout.control_path("logs").glob("*.out")),
            transcript_path=transcripts[0] if transcripts else None,
        )
        self._store.write_derived("convergence_check.json", verdict["convergence_check"])
        self._store.write_derived("series.json", verdict["series"])
        self._convergence_summary = verdict["convergence_check"]
        self._convergence_done = True
        return verdict["residual_rows"]

    def audit_conservation(self, inlet_zones: list[str] | None = None, outlet_zones: list[str] | None = None) -> dict[str, Any]:
        assert self.solver is not None
        ins = list(inlet_zones or self._inlet_zones)
        outs = list(outlet_zones or self._outlet_zones)
        all_zones = ins + outs
        flux_rel = "raw/flux_report.txt"
        flux_receipt_rel = "raw/flux_receipt.json"
        flux_txt = self._store.path_for(flux_rel)
        self._probe_call(
            "compute_boundary_flux",
            lambda: self.solver.settings.results.report.fluxes.mass_flow(
                zones=all_zones,
                write_to_file=True,
                file_name=str(flux_txt).replace("\\", "/"),
            ),
            detail=f"results.report.fluxes.mass_flow(zones={all_zones})",
        )
        txt = flux_txt.read_text(encoding="gbk", errors="replace") if flux_txt.is_file() else ""
        surfaces: list[dict[str, Any]] = []
        reported_net: float | None = None
        for line in txt.splitlines():
            m = re.search(r"([-+]?[0-9]+(?:\.[0-9]+)?(?:[eE][-+]?[0-9]+)?)\s*$", line.strip())
            if not m:
                continue
            val = float(m.group(1))
            matched_zone = next((z for z in all_zones if z in line), None)
            if matched_zone is not None:
                surfaces.append({"name": matched_zone, "value": val, "units": "kg/s", "source": flux_receipt_rel})
            elif line.strip().lower().startswith("net"):
                reported_net = val

        if not surfaces or reported_net is None:
            # The solver-reported net and per-surface values must both come from the
            # report itself; a missing value stays missing and keeps Conservation open.
            problems = []
            if not surfaces:
                problems.append("no per-surface mass flow values were parsed from the report")
            if reported_net is None:
                problems.append("the report carried no solver-reported net line")
            receipt_doc = {
                "observed_utc": _utc_now(),
                "status": "net-unavailable",
                "command": "results/report/fluxes/mass_flow",
                "accuracy": "flux-report",
                "raw_report": flux_rel,
                "values": [{"surface": s["name"], "value": s["value"], "units": "kg/s"} for s in surfaces],
                "reported_net": reported_net,
                "units": "kg/s",
                "problems": problems,
            }
            self._store.write_json(flux_receipt_rel, receipt_doc)
            summary = {
                "available": False,
                "reason": "; ".join(problems),
                "raw_report": flux_rel,
                "receipt": flux_receipt_rel,
            }
            self._flux_summary = summary
            self._conservation_done = False
            self._log_event(
                phase="execute",
                action="audit_conservation",
                target="results.report.fluxes.mass_flow",
                status="failed",
                mutating=False,
                reason=f"conservation evidence unavailable: {summary['reason']}",
            )
            return summary

        recomputed_net = float(sum(s["value"] for s in surfaces))
        total_inflow = float(sum(s["value"] for s in surfaces if s["value"] > 0.0))
        denom = max(total_inflow, 1e-12)
        rel_imb = abs(recomputed_net) / denom

        receipt_doc = {
            "observed_utc": _utc_now(),
            "status": "ok",
            "command": "results/report/fluxes/mass_flow",
            "accuracy": "flux-report",
            "raw_report": flux_rel,
            "values": [{"surface": s["name"], "value": s["value"], "units": "kg/s"} for s in surfaces],
            "reported_net": reported_net,
            "units": "kg/s",
        }
        self._store.write_json(flux_receipt_rel, receipt_doc)

        fluxes_doc = {
            "observed_utc": _utc_now(),
            "metric_id": "mass_imbalance_rel",
            "quantity": "mass_flow_rate",
            "units": "kg/s",
            "sign_convention": "positive = inflow",
            "accuracy": "flux-report",
            "flux_set": all_zones,
            "single_sided": False,
            "surfaces": surfaces,
            "reported_net": reported_net,
            "reported_net_source": "solver-net-line",
            "recomputed_net": recomputed_net,
            "net_difference": reported_net - recomputed_net,
            "denominator": {
                "mode": "total-inflow",
                "value": denom,
                "units": "kg/s",
                "definition": "sum of positive inflow boundary mass flow rates",
            },
            "relative": rel_imb,
            "relative_pct": round(rel_imb * 100.0, 6),
            "relative_criterion_id": "crit_mass_balance",
        }
        self._store.write_derived("fluxes.json", fluxes_doc)
        self._flux_summary = fluxes_doc
        self._conservation_done = True
        return fluxes_doc

    def audit_wall_yplus(self, wall_zones: list[str] | None = None, *, wall_treatment: str | None = None) -> dict[str, Any]:
        assert self.solver is not None
        from ansys.fluent.core import ScalarFieldDataRequest, SurfaceDataType, SurfaceFieldDataRequest

        zones = list(wall_zones or self._wall_zones)
        wt = str(wall_treatment or self.wall_treatment)
        fd = self.solver.fields.field_data
        zone_records: list[dict[str, Any]] = []
        all_yp: list[float] = []
        all_area: list[float] = []

        # Step A: Pure scalar-only request for y-plus across all wall zones (avoids v242 mixed-batch/reduction corruption)
        yp_by_zone: dict[str, np.ndarray] = {}
        for z in zones:
            req_yp = ScalarFieldDataRequest(surfaces=[z], field_name="y-plus", node_value=False)
            yp_raw = self._probe_call(
                "get_field_data",
                lambda z=z, req_yp=req_yp: fd.get_field_data(req_yp)[z],
                detail=f"fields.field_data y-plus on {z}",
            )
            yp_by_zone[z] = np.asarray(yp_raw, dtype=float).ravel()

        # Step B: Separate exact physical area query via reduction.area + optional separate FacesNormal weights
        for z in zones:
            yp_arr = yp_by_zone.get(z, np.array([], dtype=float))
            if len(yp_arr) == 0:
                continue
            true_zone_area = float(self.solver.fields.reduction.area(locations=[z]))
            try:
                req_norm = SurfaceFieldDataRequest(surfaces=[z], data_types=[SurfaceDataType.FacesNormal])
                norm_raw = fd.get_field_data(req_norm)[z]
                normals = getattr(norm_raw, "face_normals", norm_raw)
                a_arr = np.linalg.norm(np.asarray(normals, dtype=float).reshape(-1, 3), axis=1)
                raw_sum = float(np.sum(a_arr))
                if len(a_arr) != len(yp_arr) or raw_sum <= 0.0:
                    raise ValueError("face normal area mismatch")
                if true_zone_area > 0.0:
                    a_arr = a_arr * (true_zone_area / raw_sum)
            except Exception:
                a_arr = np.full(len(yp_arr), true_zone_area / max(len(yp_arr), 1), dtype=float)

            aud = audit_yplus_arrays(yp_arr.tolist(), face_areas=a_arr.tolist(), wall_treatment=wt, zone_name=z)
            z_total_area = float(np.sum(a_arr))
            y_min = float(np.min(yp_arr))
            y_mean = float(np.sum(yp_arr * a_arr) / max(z_total_area, 1e-12))
            y_max = float(np.max(yp_arr))
            y_mean = min(max(y_mean, y_min), y_max)
            zone_records.append(
                {
                    "name": z,
                    "n_faces": int(len(yp_arr)),
                    "min": round(y_min, 4),
                    "area_weighted": round(y_mean, 4),
                    "max": round(y_max, 4),
                    "area": round(z_total_area, 6),
                    "area_units": "m^2",
                    "covered": True,
                    "area_fraction_pct": aud.get("area_fraction_pct", {}),
                    "audit_status": aud.get("status", UNKNOWN),
                }
            )
            all_yp.extend(yp_arr.tolist())
            all_area.extend(a_arr.tolist())

        global_aud = audit_yplus_arrays(all_yp, face_areas=all_area, wall_treatment=wt, zone_name="all_walls") if all_yp else {"status": FAIL}
        tot_area = sum(z["area"] for z in zone_records)
        cov_area = sum(z["area"] for z in zone_records if z["covered"])
        wall_doc = {
            "observed_utc": _utc_now(),
            "treatment": wt,
            "metric": "wall-yplus",
            "range_source": "Ansys Fluent k-omega SST y+-insensitive wall treatment ([0,1] viscous or [30,300] log-law)",
            "zones": zone_records,
            "stair_step_zones": [],
            "coverage": {
                "covered_area": round(cov_area, 6),
                "total_area": round(tot_area, 6),
                "coverage_fraction": round(cov_area / max(tot_area, 1e-12), 6),
            },
            "global_audit": global_aud,
        }
        self._store.write_derived("wall_resolution.json", wall_doc)
        self._wall_summary = wall_doc
        self._wall_yplus_done = True
        return wall_doc

    def _covered_license(self) -> bool:
        try:
            rs = json.loads(self._store.path_for("resource_status.json").read_text(encoding="utf-8"))
        except Exception:
            return False
        licenses = rs.get("licenses") if isinstance(rs.get("licenses"), list) else []
        return any(
            isinstance(item, dict)
            and item.get("status") == "checked_out"
            and item.get("active") is True
            for item in licenses
        )

    def _environment_verdict(self) -> tuple[str, str, list[str]]:
        evidence = ["run.json", "events.jsonl", "resource_status.json", "raw/probe-adapter.json"]
        problems = []
        if self._profile.status != "verified":
            problems.append(f"profile {self._profile.status} ({self._profile.detail})")
        elif not self._profile.mutations_allowed:
            problems.append("the pinned profile does not permit mutations")
        missing = [name for name in REQUIRED_CAPABILITIES if not self._probe_present(name)]
        if missing:
            problems.append("capabilities never probed: " + ", ".join(missing))
        if not self._covered_license():
            problems.append("no checked-out license is recorded in resource_status.json")
        if not self.solver:
            problems.append("no solver session was attached")
        if problems:
            return UNKNOWN, "Environment cannot close: " + "; ".join(problems), evidence
        return (
            EVIDENCE_COMPLETE,
            "Pinned profile artifacts re-hashed against their fingerprint, every required "
            "capability probed with a real call, and the license checkout recorded.",
            evidence,
        )

    def _flush_adapter_inventory(self) -> None:
        """Write the adapter receipt and run.json.adapters from probes that actually ran."""
        rel = "raw/probe-adapter.json"
        path = self._store.path_for(rel)
        names = [probe["name"] for probe in self._probes if probe["present"]]
        missing = [name for name in REQUIRED_CAPABILITIES if not self._probe_present(name)]
        receipt = {
            "probed_utc": _utc_now(),
            "route": "pyfluent-direct",
            "inventory_kind": "client-capabilities",
            "settings_source": "solver.settings",
            "capabilities": self._probes,
            "inventory_names": names,
            "inventory_complete": not missing,
            "missing_capabilities": missing,
        }
        self._store.write_json(rel, receipt)

        run_path = self._store.path_for("run.json")
        run_obj = json.loads(run_path.read_text(encoding="utf-8"))
        environment = run_obj.get("environment") if isinstance(run_obj.get("environment"), dict) else {}
        solver = environment.get("solver") if isinstance(environment.get("solver"), dict) else {}
        run_obj["adapters"] = (
            [
                {
                    "id": "live-solver",
                    "capability": "live-solver",
                    "route": "pyfluent-direct",
                    "server_id": None,
                    "server_version": solver.get("product_version"),
                    "inventory_kind": "client-capabilities",
                    "inventory_utc": receipt["probed_utc"],
                    "inventory_names": names,
                    "inventory_sha256": _sha256_file(path),
                    "probe_evidence": rel,
                    "notes": (
                        f"GuardedFluentRun direct PyFluent session; probed "
                        f"{len(names)}/{len(REQUIRED_CAPABILITIES)} required capabilities"
                    ),
                }
            ]
            if names
            else []
        )
        self._store.write_json("run.json", run_obj)

    def finalize_and_validate(self) -> dict[str, Any]:
        now = _utc_now()
        self._flush_adapter_inventory()

        if not self._probes:
            receipt = {
                "exit_code": None,
                "closure_status": FAIL,
                "structural_problem_count": None,
                "reason": (
                    "no solver capability was probed before exit, so the environment gate "
                    "has no inventory and the run carries no live route"
                ),
            }
            self._store.write_json("validation_receipt.json", receipt)
            self._validation_result = receipt
            raise GateValidationError(
                f"{self.run_dir}: no capability was probed before exit; attach or launch a "
                "solver and exercise at least one read before finalizing"
            )

        run_path = self._store.path_for("run.json")
        run_obj = json.loads(run_path.read_text(encoding="utf-8"))
        run_obj["status"] = "executing"
        run_obj["conclusion_level"] = "documented"
        self._store.write_json("run.json", run_obj)

        declared = list(self._declared_gates)
        flux_available = bool(self._flux_summary) and self._flux_summary.get("available") is not False
        mass_ok = (
            flux_available
            and float(self._flux_summary.get("relative", 1.0))
            <= self.limits.mass_imbalance_limit_pct / 100.0
        )
        conv_ok = self._convergence_summary.get("solve_outcome") == "converged"
        c_last = (self._convergence_summary.get("continuity") or {}).get("last")
        wall_status = (self._wall_summary.get("global_audit") or {}).get("status", UNKNOWN)

        plan: dict[str, dict[str, Any]] = {}

        def plan_gate(
            name: str,
            verdict: str,
            reason: str,
            evidence: list[str],
            *,
            observed: dict[str, Any] | None = None,
            criteria: list[str] | None = None,
        ) -> None:
            plan[name] = {
                "verdict": verdict,
                "reason": reason,
                "evidence": evidence,
                "observed": observed,
                "criteria": criteria,
            }

        env_verdict, env_reason, env_evidence = self._environment_verdict()
        plan_gate("environment", env_verdict, env_reason, env_evidence)
        preflight_evidence = (
            ["derived/preflight_bundle.json"]
            if (self.derived_dir / "preflight_bundle.json").is_file()
            else []
        )

        inputs_ok = bool(self.inputs_map) and all(path.is_file() for path in self.inputs_map.values())
        plan_gate(
            "inputs",
            EVIDENCE_COMPLETE if inputs_ok else UNKNOWN,
            (
                "Source inputs hashed by init_run and rechecked by validate_run --check-inputs."
                if inputs_ok
                else "One or more declared inputs no longer exist on disk."
            ),
            ["run.json", *preflight_evidence],
        )
        plan_gate(
            "baseline_audit",
            EVIDENCE_COMPLETE if self._baseline_done else UNKNOWN,
            (
                "Baseline zones, models, and numerics inventoried from the live session."
                if self._baseline_done
                else "No case/data load was baselined in this run."
            ),
            ["derived/baseline.json"],
        )
        plan_gate(
            "resource_capacity",
            EVIDENCE_COMPLETE if self._resource_ok else UNKNOWN,
            f"Abort threshold {self._abort.get('threshold')} {self._abort.get('units')} from {self._abort.get('basis')}.",
            ["run.json", "resource_status.json", *preflight_evidence],
        )
        plan_gate(
            "mesh",
            EVIDENCE_COMPLETE if self._mesh_complete else UNKNOWN,
            (
                "Mesh quality and boundary-layer readback recorded with its source."
                if self._mesh_complete
                else self._mesh_reason
            ),
            ["derived/mesh.json", *preflight_evidence],
        )
        if self.mode == "resume" and self._baseline_done:
            plan_gate(
                "initialization",
                EVIDENCE_COMPLETE,
                "Resume mode proven: no initialization executed.",
                ["derived/baseline.json", "events.jsonl"],
            )
        else:
            plan_gate(
                "initialization",
                UNKNOWN,
                (
                    "Fresh-solve mode requires an explicit initialization step; none was "
                    "recorded before exit."
                    if self.mode == "fresh-solve"
                    else "No resume baseline proves that initialization was skipped."
                ),
                ["events.jsonl"],
            )

        outcome = self._convergence_summary.get("solve_outcome")
        if conv_ok:
            plan_gate(
                "convergence",
                EVIDENCE_COMPLETE,
                "Every monitored residual met the predeclared target.",
                ["derived/convergence_check.json", "derived/series.json"],
                criteria=["crit_continuity"],
                observed={"value": c_last, "units": "1", "window": "last-iter"},
            )
        elif not self._convergence_done or (
            outcome == "unconverged"
            and self._convergence_summary.get("outcome_detail") == "no_post_mutation_iterations"
        ):
            plan_gate(
                "convergence",
                UNKNOWN,
                (
                    "No solve segment was executed in this run, so convergence was not tested."
                    if self._convergence_summary.get("outcome_detail") == "no_post_mutation_iterations"
                    else "No monitor set was read, so convergence has no evidence."
                ),
                ["derived/convergence_check.json"],
                criteria=["crit_continuity"],
                observed={"value": c_last, "units": "1", "window": "last-iter"},
            )
        else:
            plan_gate(
                "convergence",
                FAIL,
                f"Convergence outcome={outcome}; detail={self._convergence_summary.get('outcome_detail')}; "
                f"last continuity={c_last}, target={self.limits.continuity_target}.",
                ["derived/convergence_check.json", "derived/series.json"],
                criteria=["crit_continuity"],
                observed={"value": c_last, "units": "1", "window": "last-iter"},
            )

        if flux_available:
            plan_gate(
                "conservation",
                EVIDENCE_COMPLETE if mass_ok else FAIL,
                (
                    f"Mass imbalance {self._flux_summary.get('relative_pct')}% "
                    f"(limit {self.limits.mass_imbalance_limit_pct}%)."
                    if mass_ok
                    else f"Mass imbalance {self._flux_summary.get('relative_pct')}% exceeds "
                    f"the declared {self.limits.mass_imbalance_limit_pct}% limit."
                ),
                ["derived/fluxes.json", "raw/flux_receipt.json", "raw/flux_report.txt"],
                criteria=["crit_mass_balance"],
                observed={"value": self._flux_summary.get("relative"), "units": "1", "window": "final"},
            )
        else:
            plan_gate(
                "conservation",
                UNKNOWN,
                str(self._flux_summary.get("reason") or "No mass-flow report was obtained."),
                ["raw/flux_receipt.json"],
                criteria=["crit_mass_balance"],
            )

        if not self._wall_yplus_done:
            plan_gate(
                "wall_resolution",
                UNKNOWN,
                "No wall y+ audit was produced before exit.",
                ["derived/wall_resolution.json"],
            )
        elif wall_status in (EVIDENCE_COMPLETE, "WARN"):
            plan_gate(
                "wall_resolution",
                EVIDENCE_COMPLETE,
                f"Wall y+ audited across {len(self._wall_summary.get('zones', []))} wall zones "
                f"(global_status={wall_status}).",
                ["derived/wall_resolution.json"],
                observed={
                    "value": (self._wall_summary.get("global_audit") or {}).get("area_weighted_mean"),
                    "units": "1",
                    "window": "final",
                },
            )
        else:
            plan_gate(
                "wall_resolution",
                FAIL,
                f"Wall y+ audit returned {wall_status} over "
                f"{len(self._wall_summary.get('zones', []))} wall zones.",
                ["derived/wall_resolution.json"],
                observed={
                    "value": (self._wall_summary.get("global_audit") or {}).get("area_weighted_mean"),
                    "units": "1",
                    "window": "final",
                },
            )

        plan_gate(
            "delivery",
            EVIDENCE_COMPLETE,
            "Run record, events, derived evidence, and outputs manifest persisted.",
            ["run.json", "events.jsonl", "gates.json", "outputs.json"],
        )

        from .l4a_artifacts import build_l4a_gate_plan
        for name, spec in build_l4a_gate_plan(self.run_dir).items():
            if name == "wall_resolution" and self._wall_yplus_done:
                continue
            plan[name] = spec

        projection = write_run_gates(
            plan, declared=declared, run_dir=self.run_dir, evaluated_utc=now
        )
        closure = projection["closure"]

        for rel, kind, sources, metric_ids, units in (
            ("derived/baseline.json", "report", ["run.json"], [], "1"),
            ("derived/mesh.json", "report", ["run.json"], [], "1"),
            ("derived/preflight_bundle.json", "report", ["run.json"], [], "1"),
            ("derived/fluxes.json", "report", ["raw/flux_receipt.json"], ["mass_imbalance_rel"], "kg/s"),
            ("derived/wall_resolution.json", "report", ["derived/baseline.json"], ["wall_yplus"], "1"),
            ("derived/convergence_check.json", "report", ["derived/series.json"], ["continuity_residual"], "1"),
            ("derived/series.json", "data", ["events.jsonl"], ["continuity_residual"], "1"),
        ):
            self._store.register_output(
                rel,
                kind=kind,
                producer="GuardedFluentRun",
                sources=sources,
                metric_ids=metric_ids,
                units=units,
            )
        # L4a producers register themselves through commit_l4a_receipt; a glob
        # here would add a second, generic manifest entry for the same receipt.
        outputs_doc = json.loads(self._store.path_for("outputs.json").read_text(encoding="utf-8"))
        merged_outputs: dict[str, dict[str, Any]] = {}
        for item in [*(outputs_doc.get("outputs") or []), *self._saved_outputs, *self._store.outputs]:
            if isinstance(item, dict) and item.get("path"):
                merged_outputs[str(item["path"])] = item
        outputs_doc["outputs"] = list(merged_outputs.values())
        self._store.write_json("outputs.json", outputs_doc)

        cmd = [sys.executable, str(VALIDATE_RUN_PY), str(self.run_dir), "--check-inputs"]
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        try:
            parsed = json.loads(proc.stdout) if proc.stdout.strip() else {"raw_stdout": proc.stdout, "raw_stderr": proc.stderr}
        except json.JSONDecodeError:
            parsed = {"raw_stdout": proc.stdout, "raw_stderr": proc.stderr}
        structural = parsed.get("structural_problems") if isinstance(parsed, dict) else None
        structural_count = len(structural) if isinstance(structural, list) else -1
        if proc.returncode == EXIT_OK and structural_count == 0:
            closure_status = PASS
        elif proc.returncode == EXIT_UNCLOSED and structural_count == 0:
            closure_status = "UNCLOSED"
        else:
            closure_status = FAIL
        overall = overall_verdict(
            structural=structural_count != 0,
            closed=bool(closure["closed"]),
        )
        validator_status = parsed.get("status") if isinstance(parsed, dict) else None
        if validator_status in {PASS, "UNCLOSED", FAIL} and validator_status != overall:
            raise GateValidationError(
                f"{self.run_dir}: canonical gate projection overall {overall!r} disagrees "
                f"with validate_run status {validator_status!r}; gates.json and the validator "
                "must consume the same closure"
            )
        result = {
            "exit_code": proc.returncode,
            "closure_status": closure_status,
            "structural_problem_count": structural_count,
            "closure": closure,
            "overall": overall,
            "report": parsed,
        }
        self._store.write_json("validation_receipt.json", result)
        self._validation_result = result
        from .human_summary import refresh_human_views
        refresh_human_views(self.run_dir, runs_dir=self.run_dir.parent)

        if structural_count != 0 or proc.returncode not in (EXIT_OK, EXIT_UNCLOSED):
            raise GateValidationError(
                f"validate_run.py failed with exit_code={proc.returncode} "
                f"(structural_problems={structural_count}) on {self.run_dir}:\n"
                + json.dumps(parsed, indent=2, ensure_ascii=False)
            )
        if closure_status == PASS:
            return result

        open_gates = [
            f"{gate['name']}={gate['verdict']}" for gate in closure["open_gates"]
        ]
        message = (
            f"{self.run_dir} is UNCLOSED (validate_run exit 3): gates {open_gates} remain "
            "at or below EVIDENCE-COMPLETE and a named approver has not signed. Exit 0 is "
            "mandatory before closure is claimed."
        )
        if self.strict_validate:
            raise GateValidationError(message)
        return result
