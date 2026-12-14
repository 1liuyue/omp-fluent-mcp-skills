"""Declarative JSON gate schema compiler & verifier for ``fluent-sim-flow``.

Compiles ``.omp/skills/fluent-sim-flow/references/{gates,modes}.md`` (via
``gate_table.py``) into a machine-readable JSON schema at
``omp_platform/data/gates.schema.json`` so CI, MCP tools, and external agents
can consume the exact gate contract without parsing Markdown regexes.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SKILL_ROOT = _REPO_ROOT / ".omp" / "skills" / "fluent-sim-flow"
_GATE_TABLE_PATH = _SKILL_ROOT / "scripts" / "gate_table.py"
_DEFAULT_SCHEMA_PATH = Path(__file__).resolve().parent / "data" / "gates.schema.json"


def _load_gate_table() -> Any:
    spec = importlib.util.spec_from_file_location("omp_skill_gate_table", _GATE_TABLE_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {_GATE_TABLE_PATH}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def compile_gate_schema(skill_root: Path | None = None) -> dict[str, Any]:
    """Compile the declarative gate contract from skill Markdown tables into JSON."""
    root = skill_root or _SKILL_ROOT
    gt = _load_gate_table()
    contract = gt.load_contract(root / "references" / "gates.md", root / "references" / "modes.md")
    return {
        "schema_version": int(getattr(gt, "SCHEMA_VERSION", 4)),
        "contract_revision": int(getattr(gt, "CONTRACT_REVISION", 3)),
        "source_skill": "fluent-sim-flow",
        "dependency_stages": [list(stage) for stage in contract.dependency_stages],
        "dependency_order": list(contract.dependency_order),
        "gates": {
            gid: {
                "name": g.name,
                "premise_id": g.premise_id,
                "criterion": g.criterion,
                "evidence": g.evidence,
                "upstream": sorted(contract.upstream(gid)),
            }
            for gid, g in sorted(contract.gates.items())
        },
        "steps": {
            sid: {
                "lifecycle_phase": step.lifecycle_phase,
                "tool_phases": list(step.tool_phases),
                "evidence_levels": list(step.evidence_levels),
                "input_roles": list(step.input_roles),
                "evidence": list(step.evidence),
                "gates": list(step.gates),
                "approval": step.approval,
                "mutating_capabilities": list(step.mutating),
                "recovery_route": step.recovery,
                "completion_predicate": step.completion,
                "owner_role": step.owner,
            }
            for sid, step in sorted(contract.steps.items())
        },
        "premises": dict(sorted(contract.premises.items())),
        "groups": {k: sorted(v) for k, v in sorted(contract.groups.items())},
        "verdicts": list(contract.verdicts),
        "modes": {
            mname: {
                "floor": sorted(floor),
                "precondition": contract.mode_preconditions.get(mname, ""),
            }
            for mname, floor in sorted(contract.mode_floors.items())
        },
        "vocabularies": {
            "statuses": sorted(gt.STATUSES),
            "conclusion_levels": sorted(gt.CONCLUSION_LEVELS),
            "event_phases": sorted(gt.EVENT_PHASES),
            "inspection_methods": sorted(gt.INSPECTION_METHODS),
            "flux_accuracy": sorted(gt.FLUX_ACCURACY),
            "conservation_pass_accuracy": sorted(gt.CONSERVATION_PASS_ACCURACY),
            "run_keys": list(gt.RUN_KEYS),
        },
    }


def sync_gate_schema(output_path: Path | None = None) -> Path:
    """Write the compiled declarative gate schema to ``omp_platform/data/gates.schema.json``."""
    target = output_path or _DEFAULT_SCHEMA_PATH
    schema = compile_gate_schema()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(schema, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return target


def verify_gate_schema(schema_path: Path | None = None) -> dict[str, Any]:
    """Verify ``gates.schema.json`` matches the live compiled skill contract."""
    target = schema_path or _DEFAULT_SCHEMA_PATH
    if not target.is_file():
        return {"ok": False, "error": f"schema missing: {target}"}
    disk = json.loads(target.read_text(encoding="utf-8"))
    live = compile_gate_schema()
    return {
        "ok": disk == live,
        "schema_path": str(target),
        "gate_count": len(live["dependency_order"]),
        "mode_count": len(live["modes"]),
    }


if __name__ == "__main__":
    out = sync_gate_schema()
    print(f"Synced declarative gate schema -> {out}")
