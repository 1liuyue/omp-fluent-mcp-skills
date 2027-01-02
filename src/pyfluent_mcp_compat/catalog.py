"""Single source of truth for the 31 flat, 100% annotation-pure MCP tools (v4.3)."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any

from omp_platform.verdicts import Verdict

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
    # Selector value -> (additionally required fields, allowed options). No union-shaped SDK inputs.
    variants: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = field(default_factory=dict)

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
            "parameters": deepcopy(self.parameters),
        }


def _flat_schema(props: dict[str, dict[str, Any]], required: tuple[str, ...] = ()) -> dict[str, Any]:
    for key, prop in props.items():
        if prop.get('type') == 'string' and 'enum' not in prop and key not in {'query', 'code_snippet', 'error_text'}:
            prop.setdefault('pattern', r'\S')
            prop.setdefault('minLength', 1)
    return {
        "type": "object",
        "properties": props,
        "required": list(required),
        "additionalProperties": False,
    }


_UNIT = {"type": "string", "enum": ["m", "mm", "in", "unknown"]}
_NUMBER = {'type': 'number'}
_SAMPLES = {"type": "array", "items": _NUMBER}
_PHYSICALITY = {
    "fields": {"type": "object", "propertyNames": {"pattern": r"\S"}, "additionalProperties": _SAMPLES},
    "field_bounds": {"type": "object", "propertyNames": {"pattern": r"\S"}, "additionalProperties": _flat_schema(
        {"min": _NUMBER, "max": _NUMBER, "strictly_positive": {"type": "boolean"}})},
    "boundary_temperature_range_k": dict(_SAMPLES, minItems=2, maxItems=2),
    "has_heat_source": {"type": "boolean", "default": False},
    "species_mass_fractions": {"type": "array", "minItems": 1, "items": dict(_SAMPLES, minItems=1)},
    "outlet_normal_velocity": _SAMPLES,
    "outlet_face_areas": {"type": "array", "items": dict(_NUMBER, exclusiveMinimum=0)},
    "profile_values": _SAMPLES,
    "max_backflow_fraction": dict(_NUMBER, minimum=0, maximum=1, default=0.05),
    "fraction_tolerance": dict(_NUMBER, minimum=0, default=1e-3),
    "temperature_overshoot_tol_k": dict(_NUMBER, minimum=0, default=0.5),
    "max_checkerboard_roughness": dict(_NUMBER, minimum=0, default=0.25),
    "min_checkerboard_sign_flips": dict(_NUMBER, minimum=0, maximum=1, default=0.70),
}
_AREAS = {'type': 'object', 'propertyNames': {'pattern': r'\S'},
          'additionalProperties': {'type': 'number', 'exclusiveMinimum': 0}}
_FACTOR = {'type': 'number', 'exclusiveMinimum': 0, 'maximum': 1}
_ADJUSTMENT = dict(_flat_schema({'urf_pressure': _FACTOR, 'urf_momentum': _FACTOR}), minProperties=1, maxProperties=1)
_PATCH = dict(_flat_schema({
    **{key: {'type': 'boolean', 'const': True} for key in (
        'load_source', 'solve_spec', 'build_mesh', 'save_reload', 'register_boundary_areas')},
    'initialize': {'type': 'string', 'enum': ['hybrid', 'standard']},
    'iterations': {'type': 'integer', 'minimum': 1},
    'boundary': {'type': 'string'}, 'thermal_boundary': {'type': 'string'},
    'velocity_m_s': _NUMBER, 'mass_flow_kg_s': _NUMBER, 'heat_flux_w_m2': _NUMBER,
    'turbulence_model': {'type': 'string'}, 'energy_enabled': {'type': 'boolean'},
    'recovery': _flat_schema({
        'symptom': {'type': 'string'}, 'current_residual': _NUMBER,
        'proposed_changes': _ADJUSTMENT, 'proposed_action': {'type': 'string'},
    }, ('symptom', 'current_residual', 'proposed_changes')),
}), minProperties=1)
_MEMORY_SCOPE = ('run_dir', 'project_dir')


TOOL_CATALOG: tuple[ToolSpec, ...] = (
    # --- L0: env (2 tools) ---
    ToolSpec(
        "env_probe",
        "env",
        "R",
        True,
        False,
        "Inspect this session and optional local config/profile files. Does not launch or check out a license.",
        parameters=_flat_schema({"config_path": {"type": "string"}, "profile_lock_path": {"type": "string"}}),
    ),
    ToolSpec(
        "memory_query",
        "env",
        "R",
        True,
        False,
        "Read scoped memory: l1 search (top_k=5), l2 requires card_id, pitfalls (top_k=2), history requires run_dir.",
        parameters=_flat_schema(
            {
                "mode": {"type": "string", "enum": ["l0", "l1", "l2", "pitfalls", "history"], "default": "l0"},
                "ranking": {"type": "string", "enum": ["hybrid", "lexical", "vector"], "default": "hybrid"},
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
                "top_k": {"type": "integer", "minimum": 0},
            }
        ),
        variants={
            'l0': ((), _MEMORY_SCOPE),
            'l1': ((), _MEMORY_SCOPE + ('stage', 'query', 'ranking', 'top_k')),
            'l2': (('card_id',), _MEMORY_SCOPE),
            'pitfalls': ((), _MEMORY_SCOPE + ('error_text', 'code_snippet', 'solver_type', 'turbulence', 'error_code', 'top_k')),
            'history': (('run_dir',), ()),
        },
    ),
    # --- L1: frame (10 tools) ---
    ToolSpec(
        "case_discover", "frame", "R", True, False,
        "Inspect offline CAD, mesh or case topology. Supply data_path only with a case.",
        parameters=_flat_schema({
            "input_path": {"type": "string"}, "declared_unit": _UNIT, "data_path": {"type": "string"},
        }, ("input_path",)),
    ),
    ToolSpec(
        "spec_compose", "frame", "W", False, False,
        "Merge a CaseGraph v4 draft and register setup/spec-draft.json. Compile only after explicit confirmation.",
        allowed_layers=("frame", "all"),
        parameters=_flat_schema({
            "run_dir": {"type": "string"}, "input_path": {"type": "string"}, "declared_unit": _UNIT,
            "base_spec": {"type": "object"}, "patch": {"type": "object"},
            "compile": {"type": "boolean", "default": False},
        }, ("run_dir",)),
        depends_on=("create_run",),
        side_effects=("filesystem_write", "artifact_register"),
    ),
    ToolSpec(
        "run_status",
        "frame",
        "R",
        True,
        False,
        "Read run facts, effective task scope, stop requests, budget, recorded gates and a summary assessment; no full evidence replay.",
        parameters=_flat_schema({"run_dir": {"type": "string"}}, ("run_dir",)),
    ),
    ToolSpec(
        "case_inspect",
        "frame",
        "R",
        True,
        False,
        "Inspect offline metadata and a summary assessment. Set verify_hashes=true for full current evidence replay.",
        parameters=_flat_schema({"run_dir": {"type": "string"}, "compare_run_dir": {"type": "string"},
                                 "verify_hashes": {"type": "boolean", "default": False}}, ("run_dir",)),
    ),
    ToolSpec(
        "api_discover",
        "frame",
        "R",
        True,
        False,
        "Search MCP catalog or inspect SP0 receipts. Use path=case_graph_spec (CaseGraph IR v4).",
        parameters=_flat_schema({"query": {"type": "string"}, "path": {"type": "string"},
                                 "mode": {"type": "string", "enum": ["solver", "meshing"], "default": "solver"},
                                 "capabilities": {"type": "boolean", "default": False},
                                 "dimension": {"type": "integer", "enum": [2, 3]}}),
    ),
    ToolSpec(
        "physics_check",
        "frame",
        "R",
        True,
        False,
        "Compute SI scales (Re, Ma, y+, turbulence), advisory internal-flow envelopes and plausibility checks. "
        "Use hydraulic diameter for length_m. Estimates are not measurement evidence.",
        parameters=_flat_schema(
            {
                "velocity_m_s": {"type": "number", "exclusiveMinimum": 0},
                "length_m": {"type": "number", "exclusiveMinimum": 0},
                "density_kg_m3": {"type": "number", "exclusiveMinimum": 0},
                "viscosity_pa_s": {"type": "number", "exclusiveMinimum": 0},
                "area_m2": {"type": "number", "exclusiveMinimum": 0},
                "target_yplus": {"type": "number", "exclusiveMinimum": 0, "default": 1.0},
                "speed_of_sound_m_s": {"type": "number", "exclusiveMinimum": 0, "default": 343.0},
                "delta_density_kg_m3": {"type": "number"},
                "gravity_m_s2": {"type": "number", "exclusiveMinimum": 0, "default": 9.81},
                "specific_heat_j_kg_k": {"type": "number", "exclusiveMinimum": 0},
                "thermal_conductivity_w_m_k": {"type": "number", "exclusiveMinimum": 0},
                "flow_length_m": {"type": "number", "exclusiveMinimum": 0},
                "roughness_m": {"type": "number", "minimum": 0, "default": 0.0},
                "heat_load_w": {"type": "number"},
                "delta_temperature_k": {"type": "number"},
                "time_step_s": {"type": "number", "exclusiveMinimum": 0},
                "cell_size_m": {"type": "number", "exclusiveMinimum": 0},
                "viscous_resistance_1_m2": {"type": "number", "minimum": 0},
                "inertial_resistance_1_m": {"type": "number", "minimum": 0},
                "observed_delta_p_pa": {"type": "number"},
                "observed_delta_t_k": {"type": "number"},
                "observed_htc_w_m2_k": {"type": "number", "minimum": 0},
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
        parameters=_flat_schema({"run_dir": {"type": "string"}, "layer": {"type": "string", "enum": list(VALID_LAYERS)}},
                                ("run_dir", "layer")),
        depends_on=("create_run",),
        side_effects=("session_layer_update",),
    ),
    ToolSpec(
        "connect",
        "frame",
        "C",
        False,
        False,
        "Open an owned solver for run_dir after resource, input, and stop checks.",
        parameters=_flat_schema({"run_dir": {"type": "string"}, "mode": {"type": "string", "enum": ["solver"], "default": "solver"},
                                 "dimension": {"type": "integer", "enum": [2, 3]}, "cores": {"type": "integer", "minimum": 1}}),
        side_effects=("solver_session_open",),
    ),
    ToolSpec(
        "disconnect",
        "frame",
        "C",
        False,
        False,
        "Close only this session. For live runs, connected=false alone does not prove exit; check exited.",
        parameters=_flat_schema({}),
        depends_on=("connect",),
        side_effects=("solver_session_close",),
    ),
    # --- L2: mesh (5 tools) ---
    ToolSpec(
        "udf_audit", "mesh", "R", True, False,
        "Hash .c/.h sources and reject precompiled binaries. AST audit pending D2. Never authorizes loading.",
        parameters=_flat_schema({"source_path": {"type": "string"}}, ("source_path",)),
    ),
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
        "Inspect HDF5 or supplied quality metrics. Only a verified Run handoff qualifies. low_re_feedback takes run_dir only.",
        parameters=_flat_schema(
            {
                "run_dir": {"type": "string"},
                "h5_path": {"type": "string"},
                "declared_unit": {"type": "string", "enum": ["m", "mm", "unknown"]},
                "profile": {"type": "string", "description": "Registered MeshProfile or low_re_feedback."},
                "min_cell_volume": {"type": "number"},
                "min_orthogonal_quality": {"type": "number"},
                "max_skewness": {"type": "number"},
                "max_aspect_ratio": {"type": "number"},
                "boundary_areas": _AREAS,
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
        "Preview with dry_run=true (no connect). Commit requires the same binding, preview_sha256 and idempotency_key.",
        ("mesh", "solve", "all"),
        parameters=_flat_schema(
            {
                "run_dir": {"type": "string"},
                "dry_run": {"type": "boolean", "default": False},
                "idempotency_key": {"type": "string"},
                "preview_sha256": {"type": "string"},
                "patch_scope": {"type": "string", "enum": ["mesh", "solve"]},
                "patch": _PATCH,
                "expected_readback": {"type": "object"},
                "boundary_areas": _AREAS,
                "simulate_crash_after_apply": {"type": "boolean", "default": False, "description": "Simulated backend only."},
            },
            ("run_dir", "patch"),
        ),
        depends_on=("create_run",),
        side_effects=("solver_state_write", "sqlite_write"),
    ),
    ToolSpec(
        "solve_monitor",
        "solve",
        "R",
        True,
        False,
        "Read worker diagnosis, signals, evidence and memory IDs. Execution summary only, not numerical acceptance.",
        parameters=_flat_schema({"run_dir": {"type": "string"}}),
    ),
    ToolSpec(
        "solve_control",
        "solve",
        "W",
        False,
        False,
        "Submit/retry on an idle live backend. Pause/resume target a Job. Interrupt stops owned work only. Initialization and save_reload preview cfd_transaction; checkpoint requires a connection.",
        ("solve", "all"),
        parameters=_flat_schema(
            {"run_dir": {"type": "string"}, "action": {"type": "string", "enum": [
                "submit", "retry", "pause", "resume", "interrupt", "initialize", "hybrid_initialize",
                "standard_initialize", "save_reload", "checkpoint"]}},
            ("run_dir", "action"),
        ),
        depends_on=("create_run",),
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
                "proposed_changes": {"type": "object", "additionalProperties": _NUMBER},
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
        "Reconcile an unknown-interrupted or dead-owner pending transaction after inspecting run_status; refuses live owners.",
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
        "Sample values or execute a read-only PostOp DAG on a verified run or explicit CFF pair.",
        parameters=_flat_schema(
            {"values": {"type": "array", "items": {"type": ["number", "array"], "items": _NUMBER, "minItems": 1}},
             "sample_limit": {"type": "integer", "minimum": 0, "default": 5},
             "chunk_size": {"type": "integer", "minimum": 1},
             "run_dir": {"type": "string"}, "cas_path": {"type": "string"}, "dat_path": {"type": "string"},
             "observation_names": {"type": "array", "items": {"type": "string", "minLength": 1},
                                   "minItems": 1, "uniqueItems": True},
             "observations": {"type": "object", "minProperties": 1, "additionalProperties": {"type": "object"}},
             "cross_check": {"type": "boolean"},
             "reference_values": {"type": "object", "additionalProperties": _NUMBER},
             "planar_depth_m": {"type": "number", "exclusiveMinimum": 0}},
        ),
    ),
    ToolSpec(
        "flux_audit",
        "post",
        "R",
        True,
        False,
        "Audit applicable Run evidence. Non-empty observed_metrics are exploratory, never a controlled receipt.",
        parameters=_flat_schema(
            {"run_dir": {"type": "string"}, "observed_metrics": {"type": "object", "additionalProperties": _NUMBER}},
            ("run_dir",),
        ),
    ),
    ToolSpec(
        "validation_audit",
        "post",
        "R",
        True,
        False,
        "yplus: yplus_values. gci: phi_coarse, phi_medium, phi_fine, r21, r32. field_coverage: planned_ids, observed_records. "
        "physicality: audit sampled fields, species, outlet backflow and profiles before rendering or reporting.",
        parameters=_flat_schema(
            {
                "mode": {"type": "string", "enum": ["yplus", "gci", "field_coverage", "physicality"]},
                **_PHYSICALITY,
                "yplus_values": {"type": "array", "items": _NUMBER},
                "wall_treatment": {"type": "string", "enum": ["low_re", "wall_function", "yplus_insensitive"],
                                   "default": "low_re"},
                "phi_coarse": {"type": "number"},
                "phi_medium": {"type": "number"},
                "phi_fine": {"type": "number"},
                "r21": {"type": "number"},
                "r32": {"type": "number"},
                "planned_ids": {"type": "array", "items": {"type": "string", "pattern": r"\S"}},
                "observed_records": {"type": "array", "items": _flat_schema(
                    {"id": {"type": "string"}, "simulated": _NUMBER, "field": _NUMBER}, ("id", "simulated", "field"))},
            },
            ("mode",),
        ),
        variants={
            'yplus': (('yplus_values',), ('wall_treatment',)),
            'gci': (('phi_coarse', 'phi_medium', 'phi_fine', 'r21', 'r32'), ()),
            'field_coverage': (('planned_ids', 'observed_records'), ()),
            'physicality': ((), tuple(_PHYSICALITY)),
        },
    ),
    # --- L5: deliver (6 tools) ---
    ToolSpec(
        "figure_render",
        "deliver",
        "W",
        False,
        False,
        "Render a frozen figure plan or a parent-bound delivery revision. Check image_rendered and the delivery assessment.",
        ("deliver", "all"),
        parameters=_flat_schema(
            {
                "run_dir": {"type": "string"},
                "return_image": {"type": "boolean", "default": False},
                "figure_id": {"type": "string", "pattern": "^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"},
                "backend": {"type": "string", "enum": ["auto", "pyvista", "paraview"], "default": "auto"},
                "template": {"type": "string", "description": "Optional registered macro for a legacy task."},
                "revision": {"type": "object", "description": "Delivery revision with parent publication and full figures list."},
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
        "Pass exactly one manifest_path (verify hashes) or figure_path (audit raster pixels).",
        parameters=_flat_schema({"figure_path": {"type": "string"}, "manifest_path": {"type": "string"},
                                 "return_image": {"type": "boolean", "default": False}}),
    ),
    ToolSpec(
        "report_build",
        "deliver",
        "W",
        False,
        False,
        "Build a diagnostic report; check assessment.delivery separately. Optional card decisions need memory_query l2 revisions.",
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
        "Record an evidence-backed gate verdict verified against current inputs, solve integrity, and delivery evidence.",
        ("deliver", "all"),
        parameters=_flat_schema(
            {
                "run_dir": {"type": "string"},
                "gate_id": {"type": "string", "enum": ["environment", "inputs", "solve_integrity", "delivery"]},
                "verdict": {"type": "string", "enum": [
                    Verdict.PASS.value, Verdict.EVIDENCE_COMPLETE.value, Verdict.UNKNOWN.value,
                    Verdict.NOT_APPLICABLE.value, Verdict.FAIL.value, Verdict.FAIL_ACCEPTED.value,
                    Verdict.BLOCKED.value]},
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
                "dry_run": {"type": "boolean", "default": True},
                "keep_latest_checkpoints": {"type": "integer", "minimum": 0, "default": 1},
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
