"""Single source of truth for the 29 flat, 100% annotation-pure MCP tools (v4.2)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

VALID_LAYERS: tuple[str, ...] = ("env", "frame", "mesh", "solve", "post", "deliver", "all")

LAYER_TO_PHASE: dict[str, str] = {
    "env": "frame",
    "frame": "frame",
    "mesh": "baseline",
    "solve": "execute",
    "post": "verify",
    "deliver": "decide",
    "all": "execute",
}


@dataclass(frozen=True)
class ToolSpec:
    """Canonical metadata for one flat, annotation-pure MCP tool."""

    name: str
    layer: str
    access: str  # "R" | "C" | "W" | "A" | "D"
    read_only_hint: bool
    destructive_hint: bool
    description: str
    allowed_layers: tuple[str, ...] = ()
    parameters: dict[str, Any] = field(default_factory=dict)
    depends_on: tuple[str, ...] = ()
    side_effects: tuple[str, ...] = ()

    def to_expected_entry(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "layer": self.layer,
            "access": self.access,
            "allowed_layers": list(self.allowed_layers or ((self.layer, "all") if not self.read_only_hint and self.access != "C" else ("all",))),
            "annotations": {
                "readOnlyHint": self.read_only_hint,
                "destructiveHint": self.destructive_hint,
            },
            "parameters": self.parameters,
        }


def _flat_schema(props: dict[str, dict[str, Any]], required: tuple[str, ...] = ()) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": props,
        "required": list(required),
        "additionalProperties": False,
    }


TOOL_CATALOG: tuple[ToolSpec, ...] = (
    # --- L0: env (2 tools) ---
    ToolSpec(
        "env_probe",
        "env",
        "R",
        True,
        False,
        "Probe host capabilities, doctor summary, v242-sp0 profile status, and current session_id.",
        parameters=_flat_schema({"config_path": {"type": "string"}, "profile_lock_path": {"type": "string"}}),
    ),
    ToolSpec(
        "memory_query",
        "env",
        "R",
        True,
        False,
        "Search scoped memory, read a card with revision or inspect run history. l1 supports hybrid, lexical and vector.",
        parameters=_flat_schema(
            {
                "mode": {"type": "string", "enum": ["l0", "l1", "l2", "pitfalls", "history"]},
                "ranking": {"type": "string", "enum": ["hybrid", "lexical", "vector"]},
                "run_dir": {"type": "string"},
                "project_dir": {"type": "string"},
                "card_id": {"type": "string"},
                "stage": {"type": "string"},
                "query": {"type": "string"},
                "error_text": {"type": "string"},
                "code_snippet": {"type": "string"},
                "solver_type": {"type": "string"},
                "turbulence": {"type": "string"},
                "error_code": {"type": "string"},
                "top_k": {"type": "integer"},
            }
        ),
    ),
    # --- L1: frame (9 tools) ---
    ToolSpec(
        "run_status",
        "frame",
        "R",
        True,
        False,
        "Read run metadata, health summary, gates, artifacts, and transaction state.",
        parameters=_flat_schema({"run_dir": {"type": "string"}}, ("run_dir",)),
    ),
    ToolSpec(
        "case_inspect",
        "frame",
        "R",
        True,
        False,
        "Read-only offline inspection of case/data metadata, stage summary, and artifact hashes.",
        parameters=_flat_schema({"run_dir": {"type": "string"}, "verify_hashes": {"type": "boolean"}}, ("run_dir",)),
    ),
    ToolSpec(
        "api_discover",
        "frame",
        "R",
        True,
        False,
        "Search MCP catalog or inspect host SP0 receipts (capabilities=true); path=simulation_spec returns v2 schema.",
        parameters=_flat_schema({"query": {"type": "string"}, "path": {"type": "string"}, "mode": {"type": "string"},
                                 "capabilities": {"type": "boolean"}, "dimension": {"type": "integer", "enum": [2, 3]}}),
    ),
    ToolSpec(
        "physics_check",
        "frame",
        "R",
        True,
        False,
        "Compute operating-point dimensionless scales (Re, Ma, y+ first-layer height, turbulence inlet estimates).",
        parameters=_flat_schema(
            {
                "velocity_m_s": {"type": "number"},
                "length_m": {"type": "number"},
                "density_kg_m3": {"type": "number"},
                "viscosity_pa_s": {"type": "number"},
                "area_m2": {"type": "number"},
                "target_yplus": {"type": "number"},
                "speed_of_sound_m_s": {"type": "number"},
                "delta_density_kg_m3": {"type": "number"},
                "gravity_m_s2": {"type": "number"},
                "specific_heat_j_kg_k": {"type": "number"},
                "thermal_conductivity_w_m_k": {"type": "number"},
            },
            ("velocity_m_s", "length_m", "density_kg_m3", "viscosity_pa_s"),
        ),
    ),
    ToolSpec(
        "create_run",
        "frame",
        "W",
        False,
        False,
        "Initialize a new SQLite-backed run directory with optional Run DAG parent lineage.",
        ("frame", "all"),
        parameters=_flat_schema(
            {
                "run_dir": {"type": "string"},
                "decision": {"type": "string"},
                "run_id": {"type": "string"},
                "parent_run_id": {"type": "string"},
                "parent_checkpoint_sha256": {"type": "string"},
            },
            ("run_dir", "decision"),
        ),
        side_effects=("sqlite_write", "filesystem_create"),
    ),
    ToolSpec(
        "set_workflow_phase",
        "frame",
        "C",
        False,
        False,
        "Set active workflow layer for the current (session_id, run_id) and return advisory memory summaries.",
        parameters=_flat_schema({"run_dir": {"type": "string"}, "layer": {"type": "string"}}, ("run_dir", "layer")),
        depends_on=("create_run",),
        side_effects=("session_layer_update",),
    ),
    ToolSpec(
        "grant_manage",
        "frame",
        "A",
        False,
        False,
        "Propose a pending Permission Grant (emitting challenge_nonce) or revoke an active grant. Cannot self-approve.",
        ("frame", "all"),
        parameters=_flat_schema(
            {
                "run_dir": {"type": "string"},
                "action": {"type": "string", "enum": ["propose", "revoke"]},
                "scope": {"type": "string"},
                "allow_actions": {"type": "array", "items": {"type": "string"}},
                "reason": {"type": "string"},
            },
            ("run_dir", "action"),
        ),
        depends_on=("create_run",),
        side_effects=("grant_state_write",),
    ),
    ToolSpec(
        "connect",
        "frame",
        "C",
        False,
        False,
        "Launch an owned solver after validating the run Grant, transaction state and frozen resource budget.",
        parameters=_flat_schema({"run_dir": {"type": "string"}, "mode": {"type": "string", "enum": ["solver"]},
                                 "dimension": {"type": "integer", "enum": [2, 3]}, "cores": {"type": "integer", "minimum": 1}}),
        side_effects=("solver_session_open",),
    ),
    ToolSpec(
        "disconnect",
        "frame",
        "C",
        False,
        False,
        "Disconnect the owned solver backend session cleanly.",
        parameters=_flat_schema({}),
        depends_on=("connect",),
        side_effects=("solver_session_close",),
    ),
    # --- L2: mesh (4 tools) ---
    ToolSpec(
        "geometry_audit",
        "mesh",
        "R",
        True,
        False,
        "Read-only STEP geometry audit (ISO header, units, entities, non-ASCII pitfall detection).",
        parameters=_flat_schema({"step_path": {"type": "string"}}, ("step_path",)),
    ),
    ToolSpec(
        "geometry_prepare",
        "mesh",
        "W",
        False,
        False,
        "Write an ASCII-sanitized working STEP copy into run/setup/geometry/ without mutating source inputs.",
        ("mesh", "all"),
        parameters=_flat_schema(
            {"run_dir": {"type": "string"}, "step_path": {"type": "string"}, "output_name": {"type": "string"}},
            ("run_dir", "step_path"),
        ),
        depends_on=("create_run", "geometry_audit"),
        side_effects=("filesystem_write", "artifact_register"),
    ),
    ToolSpec(
        "mesh_audit",
        "mesh",
        "R",
        True,
        False,
        "Read-only HDF5 mesh audit (bbox_raw + coord_unit) and physics-parameterized MeshProfile quality check.",
        parameters=_flat_schema(
            {
                "run_dir": {"type": "string"},
                "h5_path": {"type": "string"},
                "declared_unit": {"type": "string"},
                "profile": {"type": "string"},
                "min_cell_volume": {"type": "number"},
                "min_orthogonal_quality": {"type": "number"},
                "max_skewness": {"type": "number"},
                "max_aspect_ratio": {"type": "number"},
                "boundary_areas": {"type": "object"},
            }
        ),
    ),
    ToolSpec(
        "switch_to_solver",
        "mesh",
        "W",
        False,
        False,
        "Transition an active meshing session handle into solver mode safely.",
        ("mesh", "all"),
        parameters=_flat_schema({"run_dir": {"type": "string"}}, ("run_dir",)),
        depends_on=("connect", "mesh_audit"),
        side_effects=("solver_mode_transition",),
    ),
    # --- L3: solve (5 tools) ---
    ToolSpec(
        "cfd_transaction",
        "solve",
        "W",
        False,
        False,
        "Preview or commit one Saga: mesh register_boundary_areas, solve load_source, recovery, or solver settings.",
        ("mesh", "solve", "all"),
        parameters=_flat_schema(
            {
                "run_dir": {"type": "string"},
                "dry_run": {"type": "boolean"},
                "idempotency_key": {"type": "string"},
                "preview_sha256": {"type": "string"},
                "patch_scope": {"type": "string"},
                "patch": {"type": "object"},
                "expected_readback": {"type": "object"},
                "boundary_areas": {"type": "object"},
                "simulate_crash_after_apply": {"type": "boolean"},
            },
            ("run_dir", "patch"),
        ),
        depends_on=("create_run", "grant_manage", "connect"),
        side_effects=("solver_state_write", "sqlite_write"),
    ),
    ToolSpec(
        "solve_monitor",
        "solve",
        "R",
        True,
        False,
        "Read worker and committed evidence. Check diagnosis.source, state, signals, evidence and memory IDs.",
        parameters=_flat_schema({"run_dir": {"type": "string"}}),
    ),
    ToolSpec(
        "solve_control",
        "solve",
        "W",
        False,
        False,
        "Control solve jobs and checkpoints. Initialization and save_reload return previews for cfd_transaction.",
        ("solve", "all"),
        parameters=_flat_schema(
            {"run_dir": {"type": "string"}, "action": {"type": "string"}},
            ("run_dir", "action"),
        ),
        depends_on=("create_run", "grant_manage", "connect"),
        side_effects=("solver_control", "artifact_register"),
    ),
    ToolSpec(
        "recovery_diagnose",
        "solve",
        "R",
        True,
        False,
        "Review oscillation, false_convergence or divergence. Only stagnation can suggest a frozen Worker step "
        "with stage_index (zero-based), a valid checkpoint and current_residual. Read-only.",
        parameters=_flat_schema(
            {
                "run_dir": {"type": "string"},
                "symptom": {"type": "string"},
                "stage_index": {"type": "integer", "minimum": 0},
                "current_residual": {"type": "number"},
                "proposed_changes": {"type": "object"},
                "proposed_action": {"type": "string"},
                "has_valid_checkpoint": {"type": "boolean"},
            },
            ("symptom",),
        ),
    ),
    ToolSpec(
        "recover_tx",
        "solve",
        "W",
        False,
        False,
        "Out-of-band CLI guard: clearing unknown-interrupted Saga writes requires running 'omp-fluent recover-tx' outside MCP.",
        ("solve", "all"),
        parameters=_flat_schema(
            {
                "run_dir": {"type": "string"},
                "tx_id": {"type": "string"},
                "resolution": {"type": "string", "enum": ["rollback-verified", "mark-aborted", "reconciled"]},
                "operator": {"type": "string"},
            },
            ("run_dir", "tx_id", "resolution", "operator"),
        ),
        depends_on=("cfd_transaction",),
        side_effects=("sqlite_write",),
    ),
    # --- L4: post (3 tools) ---
    ToolSpec(
        "field_extract",
        "post",
        "R",
        True,
        False,
        "Memory-safe vector row sampling and chunked finite statistics over offline or extracted field arrays.",
        parameters=_flat_schema(
            {"values": {"type": "array"}, "sample_limit": {"type": "integer"}},
            ("values",),
        ),
    ),
    ToolSpec(
        "flux_audit",
        "post",
        "R",
        True,
        False,
        "Reconcile post-solve mass/energy conservation and wall y+ against frozen project specification.",
        parameters=_flat_schema(
            {"run_dir": {"type": "string"}, "observed_metrics": {"type": "object"}},
            ("run_dir", "observed_metrics"),
        ),
    ),
    ToolSpec(
        "validation_audit",
        "post",
        "R",
        True,
        False,
        "Audit wall y+ bands, strict GCI (1 <= p <= 2), or field-measurement coverage (F1a-F1d).",
        parameters=_flat_schema(
            {
                "mode": {"type": "string", "enum": ["yplus", "gci", "field_coverage"]},
                "yplus_values": {"type": "array"},
                "wall_treatment": {"type": "string"},
                "phi_coarse": {"type": "number"},
                "phi_medium": {"type": "number"},
                "phi_fine": {"type": "number"},
                "r21": {"type": "number"},
                "r32": {"type": "number"},
                "planned_ids": {"type": "array"},
                "observed_records": {"type": "array"},
            },
            ("mode",),
        ),
    ),
    # --- L5: deliver (6 tools) ---
    ToolSpec(
        "figure_render",
        "deliver",
        "W",
        False,
        False,
        "Render planned v2 fields with PyVista and Matplotlib, or prepare a recipe. Check image_rendered.",
        ("deliver", "all"),
        parameters=_flat_schema(
            {
                "run_dir": {"type": "string"},
                "figure_id": {"type": "string"},
                "backend": {"type": "string", "enum": ["auto", "pyvista", "paraview"]},
                "template": {"type": "string"},
                "preset": {"type": "string", "enum": ["thesis-cn", "sci-double-col", "sci-single-col", "slide-16x9"]},
            },
            ("run_dir", "figure_id"),
        ),
        depends_on=("create_run",),
        side_effects=("filesystem_write", "artifact_register"),
    ),
    ToolSpec(
        "figure_audit",
        "deliver",
        "R",
        True,
        False,
        "Verify manifest file hashes or check one raster image for pixel content. Layout checks run during export.",
        parameters=_flat_schema({"figure_path": {"type": "string"}, "manifest_path": {"type": "string"}}),
    ),
    ToolSpec(
        "report_build",
        "deliver",
        "W",
        False,
        False,
        "Build the evidence report. Optionally declare scoped card decisions with revision from memory_query l2.",
        ("deliver", "all"),
        parameters=_flat_schema({
            "run_dir": {"type": "string"},
            "memory_decisions": {"type": "array", "maxItems": 100, "items": _flat_schema({
                "stage": {"type": "string"}, "card_id": {"type": "string"},
                "revision": {"type": "string"}, "decision": {"type": "string", "enum": ["adopted", "rejected"]},
                "reason": {"type": "string", "maxLength": 180}
            }, ("stage", "card_id", "revision", "decision", "reason"))},
        }, ("run_dir",)),
        depends_on=("create_run",),
        side_effects=("filesystem_write", "artifact_register", "sqlite_write", "quarantine_memory_write"),
    ),
    ToolSpec(
        "approve_gate",
        "deliver",
        "A",
        False,
        False,
        "Advance a mechanical gate up to EVIDENCE-COMPLETE only; Physical PASS requires out-of-band CLI sign-off.",
        ("deliver", "all"),
        parameters=_flat_schema(
            {
                "run_dir": {"type": "string"},
                "gate_id": {"type": "string"},
                "verdict": {"type": "string"},
                "reason": {"type": "string"},
            },
            ("run_dir", "gate_id", "verdict", "reason"),
        ),
        depends_on=("create_run",),
        side_effects=("gate_state_write",),
    ),
    ToolSpec(
        "cleanup_run",
        "deliver",
        "D",
        False,
        True,
        "Preview or safely delete intermediate solve/checkpoints/ after verifying live solve/final/ SHA-256.",
        ("deliver", "all"),
        parameters=_flat_schema(
            {
                "run_dir": {"type": "string"},
                "dry_run": {"type": "boolean"},
                "keep_latest_checkpoints": {"type": "integer"},
            },
            ("run_dir",),
        ),
        depends_on=("solve_control",),
        side_effects=("filesystem_delete", "sqlite_write"),
    ),
    ToolSpec(
        "distill_pitfall",
        "deliver",
        "W",
        False,
        False,
        "Distill a sanitized micro-pitfall card into quarantine memory/candidates/ only.",
        ("deliver", "all"),
        parameters=_flat_schema(
            {
                "run_dir": {"type": "string"},
                "candidates_dir": {"type": "string"},
                "title": {"type": "string"},
                "solver_type": {"type": "string"},
                "turbulence": {"type": "string"},
                "error_code": {"type": "string"},
                "symptom_pattern": {"type": "string"},
                "minimal_fix": {"type": "string"},
                "verified_result": {"type": "string"},
                "evidence_ref": {"type": "string"},
            },
            ("run_dir", "title", "solver_type", "turbulence", "error_code", "symptom_pattern", "minimal_fix", "verified_result", "evidence_ref"),
        ),
        depends_on=("create_run",),
        side_effects=("quarantine_memory_write",),
    ),
)

# Compatibility alias for M0 callers
M0_CATALOG: tuple[ToolSpec, ...] = TOOL_CATALOG
CATALOG_BY_NAME: dict[str, ToolSpec] = {spec.name: spec for spec in TOOL_CATALOG}
