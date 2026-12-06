"""Initialize a schema-v4 fluent-sim-flow run directory skeleton (stdlib only).

Reduces framing friction for new runs by deriving declared gates directly from
``gate_table.py`` (``references/gates.md`` + ``references/modes.md``) and writing
structurally valid starter files (``run.json``, ``events.jsonl``, ``gates.json``,
``outputs.json``). Refuses to overwrite an existing ``run.json``.

Usage:
    python init_run.py --run-dir runs/my-run --mode post-only --decision "check pressure drop"
    python init_run.py --run-dir runs/my-solve --mode fresh-solve --decision "steady solve" --with-reviews
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

if __package__ in (None, "") and str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_table import (  # noqa: E402
    CONTRACT_REVISION,
    SCHEMA_VERSION,
    default_contract,
    required_gates,
)

# Conservative starter premises by mode. Undetermined premises stay null so
# required_gates() remains fail-closed until baseline inspection proves false.
_MODE_PREMISE_DEFAULTS: dict[str, dict[str, bool | None]] = {
    "audit": {
        "solver_run": False,
        "iteration_or_time_step": False,
        "discretization_claim": False,
        "multi_run": False,
        "transient_quantitative": False,
        "statistic": False,
        "figures": False,
    },
    "post-only": {
        "solver_run": False,
        "iteration_or_time_step": False,
        "mesh": False,
        "discretization_claim": False,
        "multi_run": False,
    },
    "setup": {
        "solver_run": False,
        "iteration_or_time_step": False,
        "discretization_claim": False,
        "multi_run": False,
    },
    "mesh": {
        "mesh": True,
        "resource": True,
        "solver_run": False,
        "iteration_or_time_step": False,
        "multi_run": False,
    },
    "resume": {
        "resource": True,
        "solver_run": True,
        "iteration_or_time_step": True,
        "multi_run": False,
    },
    "fresh-solve": {
        "resource": True,
        "mesh": True,
        "solver_run": True,
        "iteration_or_time_step": True,
        "multi_run": False,
    },
    "study": {
        "resource": True,
        "multi_run": True,
    },
}

_MODE_MUTATIONS: dict[str, list[str]] = {
    "audit": ["append evidence files only"],
    "post-only": ["append evidence and post-processing outputs only"],
    "setup": ["append evidence files", "write copied setup case under run directory"],
    "mesh": ["append evidence files", "generate mesh under run directory"],
    "resume": ["append evidence files", "iterate within declared budget", "save checkpoints"],
    "fresh-solve": ["append evidence files", "initialize and iterate within declared budget", "save checkpoints"],
    "study": ["append evidence files", "execute authorized child runs under run directory"],
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _input_record(spec: str) -> dict[str, Any]:
    if "=" not in spec:
        raise ValueError(f"--input must be role=path, got {spec!r}")
    role, raw_path = spec.split("=", 1)
    role = role.strip()
    if not role:
        raise ValueError(f"--input role must be non-empty in {spec!r}")
    path = Path(raw_path.strip()).expanduser().resolve()
    if not path.is_file():
        raise ValueError(f"input file does not exist: {path}")
    stat = path.stat()
    mtime = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "role": role,
        "path": str(path),
        "size": stat.st_size,
        "mtime_utc": mtime,
        "sha256": _sha256_file(path),
    }


def init_run(
    run_dir: Path,
    *,
    mode: str,
    run_id: str | None = None,
    decision: str = "TBD: state decision before execution",
    deliverables: list[str] | None = None,
    time_model: str = "steady",
    with_reviews: bool = False,
    inputs: list[str] | None = None,
    adapter_probe: Path | None = None,
    adapter_route: str = "pyfluent-compat",
    adapter_capability: str = "live-solver",
    adapter_inventory_kind: str = "mcp-tools-list",
) -> dict[str, Any]:
    contract = default_contract()
    if mode not in contract.mode_floors:
        raise ValueError(f"unknown mode {mode!r}; choose from {sorted(contract.mode_floors)}")

    target = run_dir.expanduser().resolve()
    if (target / "run.json").exists():
        raise FileExistsError(f"refusing to overwrite existing run.json in {target}")

    input_records = [_input_record(item) for item in (inputs or [])]

    now = _utc_now()
    premises: dict[str, bool | None] = {pid: None for pid in contract.premises}
    for pid, value in _MODE_PREMISE_DEFAULTS.get(mode, {}).items():
        if pid in premises:
            premises[pid] = value

    req = required_gates(mode, premises, contract)
    ordered_gates = [gid for gid in contract.dependency_order if gid in req]

    subdirs = ["logs", "checkpoints", "raw", "derived", "figures"]
    if with_reviews:
        subdirs.append("reviews")
    target.mkdir(parents=True, exist_ok=True)
    for sub in subdirs:
        (target / sub).mkdir(exist_ok=True)

    adapters: list[dict[str, Any]] = []
    if adapter_probe is not None:
        probe_src = adapter_probe.expanduser().resolve()
        if not probe_src.is_file():
            raise ValueError(f"adapter probe file does not exist: {probe_src}")
        probe_data = json.loads(probe_src.read_text(encoding="utf-8"))
        names = probe_data.get("tool_names") or probe_data.get("inventory_names") or []
        if not isinstance(names, list) or not names:
            raise ValueError("adapter probe JSON must contain non-empty 'tool_names' or 'inventory_names'")
        dest_rel = "raw/probe-adapter.json"
        dest_path = target / dest_rel
        dest_path.write_text(probe_src.read_text(encoding="utf-8"), encoding="utf-8")
        adapters.append(
            {
                "id": adapter_capability,
                "capability": adapter_capability,
                "route": adapter_route,
                "server_id": probe_data.get("server_id"),
                "server_version": probe_data.get("server_version"),
                "inventory_kind": adapter_inventory_kind,
                "inventory_utc": now,
                "inventory_names": [str(item) for item in names],
                "inventory_sha256": _sha256_file(dest_path),
                "probe_evidence": dest_rel,
                "notes": None,
            }
        )

    run_record: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "run_id": (run_id or target.name).strip(),
        "created_utc": now,
        "contract_revision": CONTRACT_REVISION,
        "mode": mode,
        "objective": {
            "decision": decision,
            "deliverables": deliverables or ["gate report"],
        },
        "authorization": {
            "mutations": list(_MODE_MUTATIONS.get(mode, ["append evidence files"])),
            "session_ownership": "owned",
            "exit_permission": False,
        },
        "physics": {
            "time": time_model,
            "models": [],
            "phases": [],
        },
        # Work limits stay unauthorized until measured and stated. A positive
        # abort threshold is what Resource capacity PASS checks for; do not plant one.
        "limits": {
            "cores": 1,
            "max_iterations": 0,
            "max_time_steps": 0,
            "checkpoint_every": 0,
            "abort": [],
        },
        "premises": premises,
        "environment": {
            "solver": {"product_version": None, "service_pack": None, "build_id": None},
            "client": {"name": None, "version": None},
            "compatibility": {
                "verdict": None,
                "official_support": None,
                "runtime_compatibility": None,
                "runtime_line": None,
                "mutations_allowed": None,
            },
            "profile": {"id": None, "fingerprint": None},
            "host": {
                "os": None,
                "cpu_count": None,
                "ram_total_bytes": None,
                "commit_limit_bytes": None,
                "free_disk_bytes": None,
            },
            "schema_version": None,
            "schema_service_pack": None,
            "schema_service_pack_source": None,
            "schema_service_pack_evidence": None,
            "session_evidence": None,
            "license_evidence": None,
        },
        "adapters": adapters,
        "references": [],
        "metrics": [],
        "criteria": [],
        "inputs": input_records,
        "input_provenance": [],
        "child_runs": [],
        "comparisons": [],
        "gates_declared": ordered_gates,
        "status": "framed",
        "conclusion_level": "unverified",
    }

    gate_entries: list[dict[str, Any]] = []
    for gid in ordered_gates:
        gate_spec = contract.gates[gid]
        premise_text = (
            "always"
            if gate_spec.premise_id == "always"
            else f"{gate_spec.premise_id}={premises.get(gate_spec.premise_id)}"
        )
        gate_entries.append(
            {
                "name": gid,
                "premise": premise_text,
                "criterion_ids": [],
                "verdict": "UNKNOWN",
                "reason": "framed; evidence not yet collected",
                "observed": {"value": None, "units": "", "window": ""},
                "evidence": [],
                "evaluated_utc": now,
                "approver": None,
                "approval_method": None,
                "accepted_by": None,
                "consequence": None,
            }
        )

    gates_doc = {
        "contract_revision": CONTRACT_REVISION,
        "gates": gate_entries,
    }
    outputs_doc = {
        "contract_revision": CONTRACT_REVISION,
        "outputs": [],
        "figures": [],
    }
    init_event = {
        "utc": now,
        "seq": 1,
        "phase": "frame",
        "action": "init_run",
        "target": "run.json",
        "mutating": False,
        "before": None,
        "after": None,
        "units": "",
        "reason": f"initialized {mode} run skeleton with {len(ordered_gates)} declared gates",
        "validation": "passed",
        "readback": None,
        "checkpoint": None,
        "status": "success",
        "retry_of": None,
    }

    (target / "run.json").write_text(json.dumps(run_record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (target / "gates.json").write_text(json.dumps(gates_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (target / "outputs.json").write_text(json.dumps(outputs_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (target / "events.jsonl").write_text(json.dumps(init_event, ensure_ascii=False) + "\n", encoding="utf-8")

    return {
        "status": "ok",
        "run_dir": str(target),
        "run_id": run_record["run_id"],
        "mode": mode,
        "gates_declared": ordered_gates,
        "with_reviews": with_reviews,
        "inputs_recorded": len(input_records),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Initialize a compliant fluent-sim-flow run skeleton.")
    parser.add_argument("--run-dir", type=Path, required=True, help="new run directory path")
    parser.add_argument("--mode", required=True, help="audit|post-only|setup|mesh|resume|fresh-solve|study")
    parser.add_argument("--run-id", default=None, help="optional run_id (defaults to directory name)")
    parser.add_argument("--decision", default="TBD: state decision before execution")
    parser.add_argument("--deliverable", action="append", default=None)
    parser.add_argument("--time", dest="time_model", choices=("steady", "transient"), default="steady")
    parser.add_argument("--with-reviews", action="store_true", help="also create reviews/ for multi-model handoffs")
    parser.add_argument("--input", action="append", default=[], help="record read-only input as role=path")
    parser.add_argument("--adapter-probe", type=Path, default=None, help="optional saved probe JSON with tool_names/inventory_names")
    parser.add_argument("--adapter-route", default="pyfluent-compat")
    parser.add_argument("--adapter-capability", default="live-solver")
    parser.add_argument("--adapter-inventory-kind", default="mcp-tools-list")
    args = parser.parse_args(argv)

    try:
        summary = init_run(
            args.run_dir,
            mode=args.mode,
            run_id=args.run_id,
            decision=args.decision,
            deliverables=args.deliverable,
            time_model=args.time_model,
            with_reviews=args.with_reviews,
            inputs=args.input,
            adapter_probe=args.adapter_probe,
            adapter_route=args.adapter_route,
            adapter_capability=args.adapter_capability,
            adapter_inventory_kind=args.adapter_inventory_kind,
        )
    except (ValueError, FileExistsError, OSError) as exc:
        print(json.dumps({"status": "error", "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
