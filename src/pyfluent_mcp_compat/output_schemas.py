"""MCP output contracts. Success fields remain optional on shared error envelopes."""
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .catalog import TOOL_CATALOG

Record = dict[str, Any]


class ToolOutputEnvelope(BaseModel):
    model_config = ConfigDict(extra="allow")

    status: str
    error_code: str | None = None
    message: str | None = None
    reason: str | None = None
    next_step: str | None = None
    command_outcome: Record | None = None


class EnvProbeOutput(ToolOutputEnvelope):
    session_id: str | None = None
    python: str | None = None
    backend_connected: bool | None = None
    backend_name: str | None = None
    backend_mode: str | None = None
    backend_status: str | None = None
    tool_count: int | None = None
    profile: Record | None = None
    host_fingerprint: str | None = None
    api_tree_v2: Record | None = None
    config: Record | None = None
    memory: Record | None = None


class MemoryQueryOutput(ToolOutputEnvelope):
    mode: str | None = None
    items: list[Record] | None = None
    card: Record | None = None
    query: str | None = None


class CaseDiscoverOutput(ToolOutputEnvelope):
    source_kind: str | None = None
    rel_path: str | None = None
    sha256: str | None = None
    data_rel_path: str | None = None
    dimension: int | None = None
    coord_unit: str | None = None
    bbox_raw: Record | None = None
    cell_count: int | None = None
    zones: Record | None = None
    regions: Record | None = None
    boundaries: Record | None = None
    interfaces: list[str] | None = None
    periodic_pairs: Record | None = None
    connectivity: Record | None = None
    entities: Record | None = None


class SpecComposeOutput(ToolOutputEnvelope):
    draft: Record | None = None
    artifact: Record | None = None
    missing_facts: list[str] | None = None
    clarifications_needed: list[str] | None = None
    ready_to_compile: bool | None = None
    precheck_errors: list[str] | None = None
    compiled: Record | None = None


class RunStatusOutput(ToolOutputEnvelope):
    task: Record | None = None
    session_id: str | None = None
    active_layer: str | None = None
    run_meta: Record | None = None
    active_grant: Record | None = None
    solve_job: Record | None = None
    gates: list[Record] | None = None
    transactions: list[Record] | None = None
    artifacts: list[Record] | None = None
    assessment: Record | None = None


class CaseInspectOutput(ToolOutputEnvelope):
    artifacts: list[Record] | None = None
    stages: Record | None = None
    lineage: list[Record] | None = None
    final_integrity: Record | None = None
    setup_snapshot: Record | None = None
    assessment: Record | None = None
    comparison: Record | None = None


class ApiDiscoverOutput(ToolOutputEnvelope):
    source: str | None = None
    count: int | None = None
    matches: list[Record] | list[str] | None = None
    nodes: Record | None = None
    children: list[str] | None = None
    truncated: bool | None = None
    capabilities: list[Record] | None = None
    operations: list[Record] | None = None
    host_fingerprint: str | None = None
    suggested_path: str | None = None
    graph_schema: Record | None = Field(None, alias="schema")


class PhysicsCheckOutput(ToolOutputEnvelope):
    scales: Record | None = None
    envelope: Record | None = None
    warnings: list[Record] | None = None
    plausibility: Record | None = None


class CreateRunOutput(ToolOutputEnvelope):
    run_dir: str | None = None
    run_meta: Record | None = None
    project_bound: bool | None = None
    memory: Record | None = None
    spec_sha256: str | None = None


class SetWorkflowPhaseOutput(ToolOutputEnvelope):
    session_id: str | None = None
    run_id: str | None = None
    active_layer: str | None = None
    updated_utc: str | None = None
    memory: Record | None = None


class ConnectOutput(ToolOutputEnvelope):
    backend: str | None = None
    version: str | None = None
    bound_run_dir: str | None = None
    mode: str | None = None
    dimension: int | None = None
    cores: int | None = None
    connected: bool | None = None


class DisconnectOutput(ToolOutputEnvelope):
    exited: bool | None = None
    connected: bool | None = None
    disconnected: bool | None = None


class UdfAuditOutput(ToolOutputEnvelope):
    source_sha256: str | None = None
    verdict: str | None = None
    audit_stage: str | None = None
    violations: list[str] | None = None
    ast_sandbox_ready: bool | None = None


class GeometryAuditOutput(ToolOutputEnvelope):
    verdict: str | None = None
    path_name: str | None = None
    size_bytes: int | None = None
    sha256: str | None = None
    entities: Record | None = None
    non_ascii_line_count: int | None = None
    length_unit: str | None = None


class GeometryPrepareOutput(ToolOutputEnvelope):
    replaced_bytes: int | None = None
    source_sha256: str | None = None
    cleaned_sha256: str | None = None
    artifact: Record | None = None


class MeshAuditOutput(ToolOutputEnvelope):
    quality_audit: Record | None = None
    h5_audit: Record | None = None
    handoff: Record | None = None
    measured: Record | None = None
    persisted: bool | None = None
    assessment: Record | None = None


class SwitchToSolverOutput(ToolOutputEnvelope):
    mode: str | None = None
    switched: bool | None = None
    session_id: str | None = None
    note: str | None = None


class CfdTransactionOutput(ToolOutputEnvelope):
    tx_id: str | None = None
    preview_sha256: str | None = None
    compiled_ops: list[Record] | None = None
    readback: Record | None = None
    checkpoint_ref: str | None = None
    idempotency_key: str | None = None


class SolveMonitorOutput(ToolOutputEnvelope):
    last_committed: Record | None = None
    solve_job: Record | None = None
    diagnosis: Record | None = None
    connected: bool | None = None
    state: Record | None = None
    convergence_plan: Record | None = None
    transient: Record | None = None


class SolveControlOutput(ToolOutputEnvelope):
    job: Record | None = None
    checkpoint_ref: str | None = None
    preview_sha256: str | None = None


class RecoveryDiagnoseOutput(ToolOutputEnvelope):
    action: str | None = None
    verdict: str | None = None
    trajectory: Record | None = None
    attempt_number: int | None = None
    remaining_attempts: int | None = None
    persisted: bool | None = None
    halted: bool | None = None
    details: Record | None = None
    memory: Record | None = None


class RecoverTxOutput(ToolOutputEnvelope):
    tx_id: str | None = None
    tx_status: str | None = None
    outcome: str | None = None
    checkpoint_ref: str | None = None


class FieldExtractOutput(ToolOutputEnvelope):
    sample: Record | None = None
    stats: Record | None = None
    observations: Record | None = None
    source: str | Record | None = None
    simulated: bool | None = None
    cross_check: Record | None = None


class FluxAuditOutput(ToolOutputEnvelope):
    matrix: list[Record] | None = None
    basis: str | None = None
    checks: Record | None = None
    overall_verdict: str | None = None
    source: str | Record | None = None
    exploratory: bool | None = None
    spec_integrity: Record | None = None
    simulated: bool | None = None
    assessment: Record | None = None


class ValidationAuditOutput(ToolOutputEnvelope):
    checked_count: int | None = None
    checks: Record | None = None
    violations: list[Record] | None = None
    warnings: list[Record] | None = None
    bands: Record | None = None
    summary: Record | None = None
    apparent_order_p: float | None = None
    convergence_ratio: float | None = None
    verdict: str | None = None
    mode: str | None = None
    wall_treatment: str | None = None
    gci_fine_pct: float | None = None
    gci_medium_pct: float | None = None
    planned_count: int | None = None
    matched_count: int | None = None
    items: list[Record] | None = None


class FigureRenderOutput(ToolOutputEnvelope):
    rendered_figures: list[str] | None = None
    publication_id: str | None = None
    report_path: str | None = None
    verdict: str | None = None
    image_path: str | None = None
    image_sha256: str | None = None
    manifest_path: str | None = None
    recipe_path: str | None = None
    qc: Record | None = None
    figure_id: str | None = None
    image_rendered: bool | None = None
    image_attached: bool | None = None
    preview_bytes: int | None = None
    preview_size: list[int] | None = None


class FigureAuditOutput(ToolOutputEnvelope):
    qc: Record | None = None
    verdict: str | None = None
    sha256: str | None = None
    path_name: str | None = None
    size_bytes: int | None = None
    image_attached: bool | None = None
    preview_bytes: int | None = None
    preview_size: list[int] | None = None


class ReportBuildOutput(ToolOutputEnvelope):
    report_path: str | None = None
    artifact: Record | None = None
    overall_verdict: str | None = None
    recovery_halted: bool | None = None
    memory_learning: Record | None = None


class ApproveGateOutput(ToolOutputEnvelope):
    gate: Record | None = None


class CleanupRunOutput(ToolOutputEnvelope):
    dry_run: bool | None = None
    verdict: str | None = None
    run_dir: str | None = None
    planned_delete: list[str] | None = None
    deleted: list[str] | None = None
    kept_checkpoints: list[str] | None = None
    reclaim_bytes: int | None = None
    deleted_file_bytes: int | None = None


class DistillPitfallOutput(ToolOutputEnvelope):
    card_id: str | None = None
    candidate_path: str | None = None


OUTPUT_MODELS: dict[str, type[ToolOutputEnvelope]] = {
    "env_probe": EnvProbeOutput,
    "memory_query": MemoryQueryOutput,
    "case_discover": CaseDiscoverOutput,
    "spec_compose": SpecComposeOutput,
    "run_status": RunStatusOutput,
    "case_inspect": CaseInspectOutput,
    "api_discover": ApiDiscoverOutput,
    "physics_check": PhysicsCheckOutput,
    "create_run": CreateRunOutput,
    "set_workflow_phase": SetWorkflowPhaseOutput,
    "connect": ConnectOutput,
    "disconnect": DisconnectOutput,
    "udf_audit": UdfAuditOutput,
    "geometry_audit": GeometryAuditOutput,
    "geometry_prepare": GeometryPrepareOutput,
    "mesh_audit": MeshAuditOutput,
    "switch_to_solver": SwitchToSolverOutput,
    "cfd_transaction": CfdTransactionOutput,
    "solve_monitor": SolveMonitorOutput,
    "solve_control": SolveControlOutput,
    "recovery_diagnose": RecoveryDiagnoseOutput,
    "recover_tx": RecoverTxOutput,
    "field_extract": FieldExtractOutput,
    "flux_audit": FluxAuditOutput,
    "validation_audit": ValidationAuditOutput,
    "figure_render": FigureRenderOutput,
    "figure_audit": FigureAuditOutput,
    "report_build": ReportBuildOutput,
    "approve_gate": ApproveGateOutput,
    "cleanup_run": CleanupRunOutput,
    "distill_pitfall": DistillPitfallOutput,
}

if len(TOOL_CATALOG) != len(OUTPUT_MODELS) or OUTPUT_MODELS.keys() != {tool.name for tool in TOOL_CATALOG}:
    raise RuntimeError("Output models must match TOOL_CATALOG one-to-one")


def get_output_model(name: str) -> type[ToolOutputEnvelope]:
    return OUTPUT_MODELS[name]
