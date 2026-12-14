"""Lightweight zero-Fluent MCP server (``omp-cfd-toolkit-mcp``).

Imports ONLY ``fastmcp`` and offline ``omp_platform`` / adapter kernels —
ZERO ``ansys-fluent-mcp`` or ``ansys-fluent-core`` imports — for sub-second
startup in pure offline preflight, mesh/DPF/figure audit, and publication
rendering workflows.

The exposed tool list is not hand-maintained: :data:`TOOLKIT_EXPOSED` is read
from the pure-metadata :mod:`._tool_catalog`, and :func:`create_toolkit_server`
fails closed if a registered tool is not catalogued (or a catalogued toolkit
tool is missing).
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from fastmcp import FastMCP

from .sop_tools import ensure_workspace_on_path

ensure_workspace_on_path()
from omp_platform.case_reader_fast import inspect_case_fast  # noqa: E402
from omp_platform.distill_pitfall import distill_pitfall  # noqa: E402
from omp_platform.figure_pipeline import compose_publication_figure  # noqa: E402

from ._tool_catalog import CATALOG
from ._worker_pool import get_worker_pool
from .adapter_dpf import dpf_probe_results_tool
from .adapter_plot import render_xy_plot_tool
from .adapter_viz import render_case_figure_tool
from .tool_artifacts import export_artifact_tool, list_artifacts_tool, show_artifact_tool
from .tool_control import (
    approve_gate_tool,
    create_run_tool,
    promote_round_tool,
    request_permission_grant_tool,
    revoke_grant_tool,
)
from .tool_mesh import audit_mesh_h5_tool
from .tool_recovery import evaluate_recovery_tool
from .tool_workflow import cfd_audit_figure_tool, cfd_audit_run_tool, cfd_preflight_tool

_PITFALLS_JSON = Path(__file__).resolve().parents[3] / "omp_platform" / "data" / "pitfalls.json"

#: Names this zero-Fluent server must expose, derived from the tool catalog.
TOOLKIT_EXPOSED: frozenset[str] = frozenset(entry.name for entry in CATALOG if entry.toolkit_exposed)


def _toolkit_tool(mcp: FastMCP, name: str, registered: set[str]):
    """Register one toolkit tool, refusing any name the catalog does not expose."""
    if name not in TOOLKIT_EXPOSED:
        raise RuntimeError(f"tool {name!r} is not catalogued as toolkit-exposed")
    registered.add(name)
    return mcp.tool(name=name)


def create_toolkit_server() -> FastMCP:
    mcp = FastMCP(
        name="omp-cfd-toolkit",
        instructions=(
            "Zero-Fluent offline CFD engineering toolkit: L0-L4b SOP preflight & audits, "
            "HDF5 mesh audit, offline DPF probe, 3D/2D publication figure pipeline, and "
            "self-evolving pitfalls catalog."
        ),
    )
    _registered: set[str] = set()

    @_toolkit_tool(mcp, "list_artifacts", _registered)
    async def list_artifacts(
        run_dir: str,
        step: str | None = None,
        result_version: str | None = None,
        kind: str | None = None,
    ) -> dict[str, Any]:
        """List manifest-backed artifact metadata."""
        return await list_artifacts_tool(run_dir, step=step, result_version=result_version, kind=kind)

    @_toolkit_tool(mcp, "show_artifact", _registered)
    async def show_artifact(run_dir: str, path: str, max_bytes: int = 65536) -> dict[str, Any]:
        """Show a bounded preview or metadata for one artifact."""
        return await show_artifact_tool(run_dir, path, max_bytes=max_bytes)

    @_toolkit_tool(mcp, "export_artifact", _registered)
    async def export_artifact(
        run_dir: str,
        path: str,
        destination: str,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """Export one artifact outside the run."""
        return await export_artifact_tool(run_dir, path, destination, overwrite=overwrite)

    @_toolkit_tool(mcp, "create_run", _registered)
    async def create_run(
        runs_dir: str,
        case: str,
        task: str,
        mode: str,
        decision: str,
        inputs: list[str] | None = None,
        deliverables: list[str] | None = None,
        tier: str | None = None,
        time_model: str = "steady",
        with_reviews: bool = False,
        adapter_probe: str | None = None,
        adapter_inventory_kind: str = "mcp-tools-list",
    ) -> dict[str, Any]:
        """Create a named run and return the permission prompt."""
        return await create_run_tool(
            runs_dir,
            case=case,
            task=task,
            mode=mode,
            decision=decision,
            inputs=inputs,
            deliverables=deliverables,
            tier=tier,
            time_model=time_model,
            with_reviews=with_reviews,
            adapter_probe=adapter_probe,
            adapter_inventory_kind=adapter_inventory_kind,
        )

    @_toolkit_tool(mcp, "request_permission_grant", _registered)
    async def request_permission_grant(
        run_dir: str,
        action: str = "request",
        scope: str | None = None,
        grantor: str | None = None,
        confirmation: str | None = None,
    ) -> dict[str, Any]:
        """Request or confirm a human Permission Grant."""
        return await request_permission_grant_tool(
            run_dir,
            action=action,
            scope=scope,
            grantor=grantor,
            confirmation=confirmation,
        )

    @_toolkit_tool(mcp, "approve_gate", _registered)
    async def approve_gate(
        run_dir: str,
        gate: str,
        action: str = "request",
        verdict: str = "PASS",
        approver: str | None = None,
        confirmation: str | None = None,
        accepted_by: str | None = None,
        consequence: str | None = None,
        delegated: bool = False,
        ai_approver: str | None = None,
    ) -> dict[str, Any]:
        """Request or record a version-bound gate signoff."""
        return await approve_gate_tool(
            run_dir,
            gate=gate,
            action=action,
            verdict=verdict,
            approver=approver,
            confirmation=confirmation,
            accepted_by=accepted_by,
            consequence=consequence,
            delegated=delegated,
            ai_approver=ai_approver,
        )

    @_toolkit_tool(mcp, "revoke_grant", _registered)
    async def revoke_grant(run_dir: str) -> dict[str, Any]:
        """Revoke the active Permission Grant."""
        return await revoke_grant_tool(run_dir)

    @_toolkit_tool(mcp, "promote_round", _registered)
    async def promote_round(
        run_dir: str,
        version: str,
        case_path: str,
        dat_path: str,
    ) -> dict[str, Any]:
        """Promote a mechanically closed result version."""
        return await promote_round_tool(run_dir, version=version, case_path=case_path, dat_path=dat_path)

    @_toolkit_tool(mcp, "evaluate_recovery", _registered)
    async def evaluate_recovery(
        run_dir: str,
        transcript_path: str,
        last_checkpoint: str | None = None,
        current_iter: int | None = None,
        current_urf_p: float = 0.30,
        current_urf_m: float = 0.70,
        current_dt_s: float | None = None,
        checkpoint_continuity: float | None = None,
        continuity_target: float = 1e-4,
        max_attempts: int = 3,
        dry_run: bool = True,
        write_plan: bool = True,
    ) -> dict[str, Any]:
        """Evaluate one bounded recovery step without applying solver mutations."""
        return await evaluate_recovery_tool(
            run_dir,
            transcript_path,
            last_checkpoint=last_checkpoint,
            current_iter=current_iter,
            current_urf_p=current_urf_p,
            current_urf_m=current_urf_m,
            current_dt_s=current_dt_s,
            checkpoint_continuity=checkpoint_continuity,
            continuity_target=continuity_target,
            max_attempts=max_attempts,
            dry_run=dry_run,
            write_plan=write_plan,
        )

    @_toolkit_tool(mcp, "cfd_preflight", _registered)
    async def cfd_preflight(action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Run offline L0-L1 preflight checks (convert_operating_point, audit_step_geometry, physics_oracle_check, query_pitfalls, preflight_resources)."""
        return await cfd_preflight_tool(None, action=action, params=params)

    @_toolkit_tool(mcp, "cfd_audit_run", _registered)
    async def cfd_audit_run(action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Run offline L3-L4a run audits or distill_pitfall (autopilot_evaluate, audit_monitor_out, validate_vs_field, audit_yplus_distribution, compute_gci_sensitivity, distill_pitfall)."""
        return await cfd_audit_run_tool(None, action=action, params=params)

    @_toolkit_tool(mcp, "cfd_audit_figure", _registered)
    async def cfd_audit_figure(action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Audit or compose publication figures (audit_figure_vision, compose_publication_figure)."""
        return await cfd_audit_figure_tool(None, action=action, params=params)

    @_toolkit_tool(mcp, "inspect_case_fast", _registered)
    def inspect_case_fast_entry(
        cas_path: str,
        dat_path: str | None = None,
    ) -> dict[str, Any]:
        """Zero-license millisecond CaseFile + DataFile metadata & variable reader."""
        return inspect_case_fast(cas_path=cas_path, dat_path=dat_path)

    @_toolkit_tool(mcp, "audit_mesh_h5", _registered)
    async def audit_mesh_h5(
        mesh_path: str,
        expected_boundaries: list[str] | None = None,
        density_boxes: dict[str, dict[str, float]] | None = None,
        reference_box: str | None = None,
    ) -> dict[str, Any]:
        """Offline HDF5 mesh/case zone, cell-type and BOI auditor (zero Fluent license)."""
        return await audit_mesh_h5_tool(
            None,
            mesh_path=mesh_path,
            expected_boundaries=expected_boundaries,
            density_boxes=density_boxes,
            reference_box=reference_box,
        )

    @_toolkit_tool(mcp, "dpf_probe_results", _registered)
    async def dpf_probe_results(
        cas: str,
        dat: str,
        surface: str | None = None,
        field: str = "velocity-magnitude",
        quantity: str = "field-stats",
        phase: int | None = None,
        time_set: int | None = None,
        out_dir: str | None = None,
    ) -> dict[str, Any]:
        """Offline DPF probe of a paired CFF (.cas.h5/.dat.h5) set (supports multiphase phase & transient time_set)."""
        return await dpf_probe_results_tool(
            None,
            cas=cas,
            dat=dat,
            surface=surface,
            field=field,
            quantity=quantity,
            phase=phase,
            time_set=time_set,
            out_dir=out_dir,
        )

    @_toolkit_tool(mcp, "render_case_figure", _registered)
    async def render_case_figure(
        out_dir: str,
        scene: dict[str, Any] | list[dict[str, Any]],
        case: str | None = None,
        data: str | None = None,
        formats: str = "png",
        manifest: str | None = None,
    ) -> dict[str, Any]:
        """Offline 3D contour/vector/mesh rendering via persistent warm PyVista worker."""
        return await render_case_figure_tool(
            None,
            out_dir=out_dir,
            scene=scene,
            case=case,
            data=data,
            formats=formats,
            manifest=manifest,
        )

    @_toolkit_tool(mcp, "render_xy_plot", _registered)
    async def render_xy_plot(
        out_png: str,
        x: list[float] | None = None,
        y: list[float] | None = None,
        series: list[dict[str, Any]] | None = None,
        xlabel: str = "x",
        ylabel: str = "y",
        title: str | None = None,
        journal_preset: str | None = None,
        publication_mode: bool = False,
    ) -> dict[str, Any]:
        """Offline 2D XY plot rendering via warm Matplotlib Agg worker."""
        return await render_xy_plot_tool(
            None,
            x=x,
            y=y,
            series=series,
            out_png=out_png,
            xlabel=xlabel,
            ylabel=ylabel,
            title=title,
            journal_preset=journal_preset,
            publication_mode=publication_mode,
        )

    @_toolkit_tool(mcp, "distill_pitfall", _registered)
    def distill_pitfall_entry(
        title: str | None = None,
        symptom: str | None = None,
        root_cause: str | None = None,
        fix: str | None = None,
        category: str = "solver",
        severity: str = "warning",
        keywords: list[str] | None = None,
        source_run_dir: str | None = None,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """Distill a resolved CFD run lesson into omp_platform/data/pitfalls.json (dry_run=True by default)."""
        return distill_pitfall(
            title=title,
            symptom=symptom,
            root_cause=root_cause,
            fix=fix,
            category=category,
            severity=severity,
            keywords=keywords,
            source_run_dir=source_run_dir,
            dry_run=dry_run,
        )

    @_toolkit_tool(mcp, "compose_publication_figure", _registered)
    def compose_pub_figure(
        spec: dict[str, Any],
        out_dir: str,
        journal: str = "nature_double",
        max_autofix: int = 2,
        acceptance_run_dir: str | None = None,
    ) -> dict[str, Any]:
        """Closed-loop publication figure composer + 4-Pass/Vision audit + autofix."""
        return compose_publication_figure(
            spec=spec,
            out_dir=out_dir,
            journal=journal,
            max_autofix=max_autofix,
            acceptance_run_dir=acceptance_run_dir,
        )

    @mcp.resource("cfd://pitfalls/catalog", mime_type="application/json")
    def pitfalls_catalog_resource() -> str:
        """Read-only JSON catalog of known CFD & Fluent pitfalls."""
        if _PITFALLS_JSON.is_file():
            return _PITFALLS_JSON.read_text(encoding="utf-8")
        return json.dumps({"pitfalls": [], "note": "catalog not found"})

    @mcp.resource("cfd://worker-pool/stats", mime_type="application/json")
    def worker_pool_stats_resource() -> str:
        """Live status of the persistent warm worker pool (PyVista/Matplotlib/DPF)."""
        return json.dumps(get_worker_pool().stats(), indent=2)

    if _registered != TOOLKIT_EXPOSED:
        raise RuntimeError(
            "toolkit exposure drifted from _tool_catalog: "
            f"missing={sorted(TOOLKIT_EXPOSED - _registered)} "
            f"unexpected={sorted(_registered - TOOLKIT_EXPOSED)}"
        )
    return mcp


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="omp-cfd-toolkit-mcp")
    parser.add_argument("--transport", choices=("stdio", "http"), default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8001)
    return parser


def launcher(argv: list[str] | None = None) -> None:
    args = _parser().parse_args(argv)
    server = create_toolkit_server()
    if args.transport == "stdio":
        server.run(transport="stdio")
    else:
        server.run(transport="http", host=args.host, port=args.port)


if __name__ == "__main__":
    launcher()
