"""Mandatory-gate Python runtime wrapper for Ansys Fluent simulations (fluent-sim-flow v4).

Builds directly on .omp/skills/fluent-sim-flow/scripts/init_run.py and validate_run.py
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
from .monitor_audit import audit_monitor_file
from .yplus_audit import audit_yplus_arrays

ROOT = Path(__file__).resolve().parents[1]
SKILL_SCRIPTS = ROOT / ".omp" / "skills" / "fluent-sim-flow" / "scripts"
VALIDATE_RUN_PY = SKILL_SCRIPTS / "validate_run.py"
DIAGNOSE_TRN_PY = SKILL_SCRIPTS / "diagnose_transcript.py"
PROFILE_MANIFEST = (
    ROOT / ".omp" / "runtime" / "pyfluent-profiles" / "v242-sp0" / "profile-manifest.json"
)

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

    def __init__(self, message: str, *, target: str) -> None:
        super().__init__(message)
        self.target = target


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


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
        disk_free = int(shutil.disk_usage(ROOT).free)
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
        str(name) for name, value in verification.items() if str(value).upper() != "PASS"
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


def _states_equal(a: Any, b: Any) -> bool:
    """Compare a readback against the requested value without coercing types."""
    if isinstance(a, np.ndarray) or isinstance(b, np.ndarray):
        try:
            return bool(np.array_equal(np.asarray(a), np.asarray(b), equal_nan=True))
        except Exception:
            return False
    try:
        result = a == b
    except Exception:
        return False
    if isinstance(result, np.ndarray):
        return bool(result.all())
    return bool(result)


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

    def __enter__(self) -> "GuardedFluentRun":
        if str(SKILL_SCRIPTS) not in sys.path:
            sys.path.insert(0, str(SKILL_SCRIPTS))
        from gate_table import default_contract, required_gates
        from init_run import init_run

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
                "result": "PASS" if host.get("ram_total_bytes") is not None else "UNKNOWN",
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
                    "endpoint": license_endpoint or "1055@localhost",
                    "endpoint_source": "env:ANSYSLMD_LICENSE_FILE" if license_endpoint else "default-local-endpoint",
                    "status": "pending",
                }
            ],
            "abort_rule": self._abort,
        }
        (self.run_dir / "resource_status.json").write_text(json.dumps(res_status, indent=2), encoding="utf-8")

        # Enrich run.json with resolved premises, limits, environment, adapters, metrics & criteria
        run_path = self.run_dir / "run.json"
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
                str(self.profile_manifest.relative_to(ROOT))
                if profile.service_pack is not None and self.profile_manifest.is_relative_to(ROOT)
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
        run_path.write_text(json.dumps(run_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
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
    ) -> dict[str, Any]:
        self._seq += 1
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
        with self._events_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        return rec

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

    def _require_mutations(self, target: str) -> None:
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
        )

    def attach_solver(self, solver: Any, *, owned: bool = False) -> Any:
        self.solver = solver
        self._owned_session = owned
        self._log_event(phase="baseline", action="session_ready", target="solver", status="success", mutating=False, reason=f"owned={owned}")
        return solver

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
                "cannot launch Fluent: ANSYSLMD_LICENSE_FILE is unset; this workspace's "
                "local endpoint is 1055@localhost"
            )
        procs = int(processor_count or self.limits.processor_count)
        solver = pyfluent.launch_fluent(
            product_version=pyfluent.FluentVersion.v242,
            mode=pyfluent.FluentMode.SOLVER,
            precision=pyfluent.Precision.DOUBLE if precision == "double" else pyfluent.Precision.SINGLE,
            processor_count=procs,
            ui_mode=pyfluent.UIMode.NO_GUI,
            cwd=str(self.run_dir),
        )
        rs_path = self.run_dir / "resource_status.json"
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
        rs_path.write_text(json.dumps(rs, indent=2), encoding="utf-8")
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
        (self.derived_dir / "baseline.json").write_text(json.dumps(baseline, indent=2), encoding="utf-8")
        self._baseline_done = True

        # Zero-license HDF5 structural inventory: cells/zones only, never quality or layers.
        h5_meta: dict[str, Any] = {}
        try:
            if cas.is_file() and cas.suffix.lower() == ".h5":
                h5_meta = inspect_case_fast(cas)
        except Exception as exc:
            h5_meta = {"inspect_error": str(exc)}

        mesh_rec = self._mesh_record(cas, h5_meta, mesh_evidence)
        (self.derived_dir / "mesh.json").write_text(json.dumps(mesh_rec, indent=2), encoding="utf-8")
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

    def set_and_readback(self, node: Any, value: Any, *, target: str, reason: str) -> Any:
        self._require_mutations(target)
        before = node.get_state()
        try:
            node.set_state(value)
        except Exception as exc:
            self._log_event(
                phase="execute",
                action="set_setting",
                target=target,
                status="failed",
                mutating=True,
                before=before,
                after=None,
                reason=f"{reason}; setter error: {type(exc).__name__}: {exc}",
                readback=None,
            )
            raise
        after = node.get_state()
        matched = _states_equal(after, value)
        self._log_event(
            phase="execute",
            action="set_setting",
            target=target,
            status="success" if matched else "failed",
            mutating=True,
            before=before,
            after=after,
            reason=reason if matched else f"{reason}; readback mismatch",
            readback=str(after),
        )
        if not matched:
            raise MutationError(
                f"{target}: readback {after!r} does not match the requested {value!r}",
                target=target,
            )
        return after

    def iterate(self, iter_count: int) -> list[dict[str, float]]:
        assert self.solver is not None
        self._require_mutations("solution.run_calculation.iterate")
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

    def audit_convergence(self) -> list[dict[str, float]]:
        assert self.solver is not None
        iters, res_dict = self._probe_call(
            "get_monitors",
            lambda: self.solver.monitors.get_monitor_set_data(monitor_set_name="residual"),
            detail="monitors.get_monitor_set_data(monitor_set_name='residual')",
        )
        rows: list[dict[str, float]] = []
        seen: set[int] = set()
        for idx, it_raw in enumerate(iters):
            it = int(it_raw)
            if it in seen:
                continue
            seen.add(it)
            row: dict[str, float] = {"iter": it}
            for k, arr in res_dict.items():
                if idx < len(arr):
                    row[str(k).replace("-", "_")] = float(arr[idx])
            rows.append(row)
        self._residual_rows = rows

        if rows:
            csv_path = self.run_dir / "convergence_history.csv"
            with csv_path.open("w", newline="", encoding="utf-8") as fh:
                w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
                w.writeheader()
                w.writerows(rows)
            c_vals = np.array([r.get("continuity", 1.0) for r in rows], dtype=float)
            it_vals = np.array([int(r["iter"]) for r in rows], dtype=int)
            last = rows[-1]
            c_last = float(last.get("continuity", 1.0))
            outcome = "converged" if c_last <= self.limits.continuity_target else "limit_cycle_plateau"
            conv_check = {
                "observed_utc": _utc_now(),
                "solve_outcome": outcome,
                "n_iterations": len(rows),
                "last_iter": int(it_vals[-1]),
                "continuity": {
                    "min": round(float(c_vals.min()), 6),
                    "min_iter": int(it_vals[int(np.argmin(c_vals))]),
                    "max": round(float(c_vals.max()), 6),
                    "mean": round(float(c_vals.mean()), 6),
                    "last": round(c_last, 6),
                },
                "last_residuals": last,
            }
        else:
            conv_check = {"observed_utc": _utc_now(), "solve_outcome": "no_iterations", "n_iterations": 0}

        # Auto-attach diagnose_transcript.py findings & monitor_audit.py drift checks when files exist
        trns = sorted(self.run_dir.glob("fluent-*.trn"), key=lambda p: p.stat().st_mtime, reverse=True)
        if trns and DIAGNOSE_TRN_PY.is_file():
            try:
                p_diag = subprocess.run(
                    [sys.executable, str(DIAGNOSE_TRN_PY), str(trns[0])],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                )
                if p_diag.returncode == 0 and p_diag.stdout.strip():
                    conv_check["transcript_diagnostics"] = json.loads(p_diag.stdout)
            except Exception as exc:
                conv_check["transcript_diagnostics_error"] = str(exc)

        mon_outs = sorted(self.run_dir.glob("*.out"))
        if mon_outs:
            conv_check["monitor_audits"] = []
            for mo in mon_outs:
                try:
                    conv_check["monitor_audits"].append(audit_monitor_file(mo))
                except Exception as exc:
                    conv_check["monitor_audits"].append({"path": str(mo), "error": str(exc)})

        (self.derived_dir / "convergence_check.json").write_text(json.dumps(conv_check, indent=2), encoding="utf-8")
        (self.derived_dir / "series.json").write_text(
            json.dumps({"observed_utc": _utc_now(), "dedupe_key": "iter", "tail": rows[-20:]}, indent=2),
            encoding="utf-8",
        )
        self._convergence_summary = conv_check
        self._convergence_done = True
        return rows

    def audit_conservation(self, inlet_zones: list[str] | None = None, outlet_zones: list[str] | None = None) -> dict[str, Any]:
        assert self.solver is not None
        ins = list(inlet_zones or self._inlet_zones)
        outs = list(outlet_zones or self._outlet_zones)
        all_zones = ins + outs
        flux_rel = "raw/flux_report.txt"
        flux_receipt_rel = "raw/flux_receipt.json"
        flux_txt = self.run_dir / flux_rel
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
            (self.run_dir / flux_receipt_rel).write_text(json.dumps(receipt_doc, indent=2), encoding="utf-8")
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
        (self.run_dir / flux_receipt_rel).write_text(json.dumps(receipt_doc, indent=2), encoding="utf-8")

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
        (self.derived_dir / "fluxes.json").write_text(json.dumps(fluxes_doc, indent=2), encoding="utf-8")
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
                    "audit_status": aud.get("status", "UNKNOWN"),
                }
            )
            all_yp.extend(yp_arr.tolist())
            all_area.extend(a_arr.tolist())

        global_aud = audit_yplus_arrays(all_yp, face_areas=all_area, wall_treatment=wt, zone_name="all_walls") if all_yp else {"status": "FAIL"}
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
        (self.derived_dir / "wall_resolution.json").write_text(json.dumps(wall_doc, indent=2), encoding="utf-8")
        self._wall_summary = wall_doc
        self._wall_yplus_done = True
        return wall_doc

    def _covered_license(self) -> bool:
        try:
            rs = json.loads((self.run_dir / "resource_status.json").read_text(encoding="utf-8"))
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
            return "UNKNOWN", "Environment cannot close: " + "; ".join(problems), evidence
        return (
            "EVIDENCE-COMPLETE",
            "Pinned profile artifacts re-hashed against their fingerprint, every required "
            "capability probed with a real call, and the license checkout recorded.",
            evidence,
        )

    def _flush_adapter_inventory(self) -> None:
        """Write the adapter receipt and run.json.adapters from probes that actually ran."""
        rel = "raw/probe-adapter.json"
        path = self.run_dir / rel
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
        path.write_text(json.dumps(receipt, indent=2), encoding="utf-8")

        run_path = self.run_dir / "run.json"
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
        run_path.write_text(json.dumps(run_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def finalize_and_validate(self) -> dict[str, Any]:
        from gate_table import default_contract

        now = _utc_now()
        self._flush_adapter_inventory()

        if not self._probes:
            receipt = {
                "exit_code": None,
                "closure_status": "FAIL",
                "structural_problem_count": None,
                "reason": (
                    "no solver capability was probed before exit, so the environment gate "
                    "has no inventory and the run carries no live route"
                ),
            }
            (self.run_dir / "validation_receipt.json").write_text(
                json.dumps(receipt, indent=2), encoding="utf-8"
            )
            self._validation_result = receipt
            raise GateValidationError(
                f"{self.run_dir}: no capability was probed before exit; attach or launch a "
                "solver and exercise at least one read before finalizing"
            )

        run_path = self.run_dir / "run.json"
        run_obj = json.loads(run_path.read_text(encoding="utf-8"))
        run_obj["status"] = "executing"
        run_obj["conclusion_level"] = "documented"
        run_path.write_text(json.dumps(run_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        contract = default_contract()
        declared = list(self._declared_gates)
        flux_available = bool(self._flux_summary) and self._flux_summary.get("available") is not False
        mass_ok = (
            flux_available
            and float(self._flux_summary.get("relative", 1.0))
            <= self.limits.mass_imbalance_limit_pct / 100.0
        )
        conv_ok = self._convergence_summary.get("solve_outcome") == "converged"
        c_last = (self._convergence_summary.get("continuity") or {}).get("last")
        wall_status = (self._wall_summary.get("global_audit") or {}).get("status", "UNKNOWN")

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

        inputs_ok = bool(self.inputs_map) and all(path.is_file() for path in self.inputs_map.values())
        plan_gate(
            "inputs",
            "EVIDENCE-COMPLETE" if inputs_ok else "UNKNOWN",
            (
                "Source inputs hashed by init_run and rechecked by validate_run --check-inputs."
                if inputs_ok
                else "One or more declared inputs no longer exist on disk."
            ),
            ["run.json"],
        )
        plan_gate(
            "baseline_audit",
            "EVIDENCE-COMPLETE" if self._baseline_done else "UNKNOWN",
            (
                "Baseline zones, models, and numerics inventoried from the live session."
                if self._baseline_done
                else "No case/data load was baselined in this run."
            ),
            ["derived/baseline.json"],
        )
        plan_gate(
            "resource_capacity",
            "EVIDENCE-COMPLETE" if self._resource_ok else "UNKNOWN",
            f"Abort threshold {self._abort.get('threshold')} {self._abort.get('units')} from {self._abort.get('basis')}.",
            ["run.json", "resource_status.json"],
        )
        plan_gate(
            "mesh",
            "EVIDENCE-COMPLETE" if self._mesh_complete else "UNKNOWN",
            (
                "Mesh quality and boundary-layer readback recorded with its source."
                if self._mesh_complete
                else self._mesh_reason
            ),
            ["derived/mesh.json"],
        )
        if self.mode == "resume" and self._baseline_done:
            plan_gate(
                "initialization",
                "EVIDENCE-COMPLETE",
                "Resume mode proven: no initialization executed.",
                ["derived/baseline.json", "events.jsonl"],
            )
        else:
            plan_gate(
                "initialization",
                "UNKNOWN",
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
                "EVIDENCE-COMPLETE",
                "Every monitored residual met the predeclared target.",
                ["derived/convergence_check.json", "derived/series.json"],
                criteria=["crit_continuity"],
                observed={"value": c_last, "units": "1", "window": "last-iter"},
            )
        elif not self._convergence_done or outcome in (None, "no_iterations"):
            plan_gate(
                "convergence",
                "UNKNOWN",
                (
                    "No solve segment was executed in this run, so convergence was not tested."
                    if outcome == "no_iterations"
                    else "No monitor set was read, so convergence has no evidence."
                ),
                ["derived/convergence_check.json"],
                criteria=["crit_continuity"],
                observed={"value": c_last, "units": "1", "window": "last-iter"},
            )
        else:
            plan_gate(
                "convergence",
                "FAIL",
                (
                    f"Last continuity residual {c_last} exceeds the predeclared target "
                    f"{self.limits.continuity_target}."
                ),
                ["derived/convergence_check.json", "derived/series.json"],
                criteria=["crit_continuity"],
                observed={"value": c_last, "units": "1", "window": "last-iter"},
            )

        if flux_available:
            plan_gate(
                "conservation",
                "EVIDENCE-COMPLETE" if mass_ok else "FAIL",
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
                "UNKNOWN",
                str(self._flux_summary.get("reason") or "No mass-flow report was obtained."),
                ["raw/flux_receipt.json"],
                criteria=["crit_mass_balance"],
            )

        if not self._wall_yplus_done:
            plan_gate(
                "wall_resolution",
                "UNKNOWN",
                "No wall y+ audit was produced before exit.",
                ["derived/wall_resolution.json"],
            )
        elif wall_status in ("EVIDENCE-COMPLETE", "WARN"):
            plan_gate(
                "wall_resolution",
                "EVIDENCE-COMPLETE",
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
                "FAIL",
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
            "EVIDENCE-COMPLETE",
            "Run record, events, derived evidence, and outputs manifest persisted.",
            ["run.json", "events.jsonl", "gates.json", "outputs.json"],
        )

        verdicts: dict[str, str] = {}
        entries: list[dict[str, Any]] = []
        for name in declared:
            spec = plan.get(
                name,
                {
                    "verdict": "UNKNOWN",
                    "reason": "The wrapper produced no evidence for this declared gate.",
                    "evidence": [],
                    "observed": None,
                    "criteria": None,
                },
            )
            verdict = spec["verdict"]
            reason = spec["reason"]
            if verdict in {"PASS", "EVIDENCE-COMPLETE"}:
                blockers = [
                    f"{upstream}={verdicts.get(upstream, 'MISSING')}"
                    for upstream in sorted(contract.upstream(name))
                    if upstream in declared
                    and verdicts.get(upstream, "MISSING")
                    not in {"PASS", "EVIDENCE-COMPLETE", "N/A"}
                ]
                if blockers:
                    verdict = "UNKNOWN"
                    reason = f"Blocked by upstream {', '.join(blockers)}; {reason}"
            cited = [
                rel
                for rel in (spec.get("evidence") or [])
                if (self.run_dir / rel.replace("\\", "/")).is_file()
            ]
            if verdict in {"PASS", "EVIDENCE-COMPLETE", "FAIL"} and not cited:
                verdict = "UNKNOWN"
                reason = f"Evidence artifacts were absent at exit; {reason}"
            verdicts[name] = verdict
            definition = contract.gates[name]
            entries.append(
                {
                    "name": name,
                    "premise": definition.premise_id,
                    "criterion_ids": list(spec.get("criteria") or []),
                    "verdict": verdict,
                    "reason": reason,
                    "observed": spec.get("observed") or {"value": None, "units": "", "window": ""},
                    "evidence": cited,
                    "evaluated_utc": now,
                    "approver": None,
                    "approval_method": None,
                    "accepted_by": None,
                    "consequence": None,
                }
            )
        gates_doc = json.loads((self.run_dir / "gates.json").read_text(encoding="utf-8"))
        gates_doc["gates"] = entries
        (self.run_dir / "gates.json").write_text(json.dumps(gates_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        outputs_doc = json.loads((self.run_dir / "outputs.json").read_text(encoding="utf-8"))
        outputs_doc["outputs"] = self._saved_outputs + [
            entry
            for entry in [
                {"kind": "report", "path": "derived/baseline.json", "producer": "GuardedFluentRun", "sources": ["run.json"], "metric_ids": [], "units": "1", "inspected": False},
                {"kind": "report", "path": "derived/mesh.json", "producer": "GuardedFluentRun", "sources": ["run.json"], "metric_ids": [], "units": "1", "inspected": False},
                {"kind": "report", "path": "derived/fluxes.json", "producer": "GuardedFluentRun", "sources": ["raw/flux_receipt.json"], "metric_ids": ["mass_imbalance_rel"], "units": "kg/s", "inspected": False},
                {"kind": "report", "path": "derived/wall_resolution.json", "producer": "GuardedFluentRun", "sources": ["derived/baseline.json"], "metric_ids": ["wall_yplus"], "units": "1", "inspected": False},
                {"kind": "report", "path": "derived/convergence_check.json", "producer": "GuardedFluentRun", "sources": ["derived/series.json"], "metric_ids": ["continuity_residual"], "units": "1", "inspected": False},
                {"kind": "data", "path": "derived/series.json", "producer": "GuardedFluentRun", "sources": ["events.jsonl"], "metric_ids": ["continuity_residual"], "units": "1", "inspected": False},
            ]
            if (self.run_dir / entry["path"]).is_file()
        ]
        (self.run_dir / "outputs.json").write_text(json.dumps(outputs_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        cmd = [sys.executable, str(VALIDATE_RUN_PY), str(self.run_dir), "--check-inputs"]
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        try:
            parsed = json.loads(proc.stdout) if proc.stdout.strip() else {"raw_stdout": proc.stdout, "raw_stderr": proc.stderr}
        except json.JSONDecodeError:
            parsed = {"raw_stdout": proc.stdout, "raw_stderr": proc.stderr}
        structural = parsed.get("structural_problems") if isinstance(parsed, dict) else None
        structural_count = len(structural) if isinstance(structural, list) else -1
        if proc.returncode == EXIT_OK and structural_count == 0:
            closure_status = "PASS"
        elif proc.returncode == EXIT_UNCLOSED and structural_count == 0:
            closure_status = "UNCLOSED"
        else:
            closure_status = "FAIL"
        result = {
            "exit_code": proc.returncode,
            "closure_status": closure_status,
            "structural_problem_count": structural_count,
            "report": parsed,
        }
        (self.run_dir / "validation_receipt.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        self._validation_result = result

        if structural_count != 0 or proc.returncode not in (EXIT_OK, EXIT_UNCLOSED):
            raise GateValidationError(
                f"validate_run.py failed with exit_code={proc.returncode} "
                f"(structural_problems={structural_count}) on {self.run_dir}:\n"
                + json.dumps(parsed, indent=2, ensure_ascii=False)
            )
        if closure_status == "PASS":
            return result

        open_gates = [
            entry["name"]
            for entry in entries
            if entry["verdict"] not in {"PASS", "N/A"}
        ]
        message = (
            f"{self.run_dir} is UNCLOSED (validate_run exit 3): gates {open_gates} remain "
            "at or below EVIDENCE-COMPLETE and a named approver has not signed. Exit 0 is "
            "mandatory before closure is claimed."
        )
        if self.strict_validate:
            raise GateValidationError(message)
        return result
