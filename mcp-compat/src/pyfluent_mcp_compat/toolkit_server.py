"""Lightweight zero-Fluent MCP server (``omp-cfd-toolkit-mcp``).

Imports ONLY ``fastmcp`` and offline ``omp_platform`` / adapter kernels —
ZERO ``ansys-fluent-mcp`` or ``ansys-fluent-core`` imports — for sub-second
startup in pure offline preflight, mesh/DPF/figure audit, and publication
rendering workflows.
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

from ._worker_pool import get_worker_pool
from .adapter_dpf import dpf_probe_results_tool
from .adapter_plot import render_xy_plot_tool
from .adapter_viz import render_case_figure_tool
from .tool_mesh import audit_mesh_h5_tool
from .tool_workflow import cfd_audit_figure_tool, cfd_audit_run_tool, cfd_preflight_tool

_PITFALLS_JSON = Path(__file__).resolve().parents[3] / "omp_platform" / "data" / "pitfalls.json"


def create_toolkit_server() -> FastMCP:
    mcp = FastMCP(
        name="omp-cfd-toolkit",
        instructions=(
            "Zero-Fluent offline CFD engineering toolkit: L0-L4b SOP preflight & audits, "
            "HDF5 mesh audit, offline DPF probe, 3D/2D publication figure pipeline, and "
            "self-evolving pitfalls catalog."
        ),
    )

    @mcp.tool(name="cfd_preflight")
    async def cfd_preflight(action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Run offline L0-L1 preflight checks (convert_operating_point, audit_step_geometry, physics_oracle_check, query_pitfalls, preflight_resources)."""
        return await cfd_preflight_tool(None, action=action, params=params)

    @mcp.tool(name="cfd_audit_run")
    async def cfd_audit_run(action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Run offline L3-L4a run audits or distill_pitfall (autopilot_evaluate, audit_monitor_out, validate_vs_field, audit_yplus_distribution, compute_gci_sensitivity, distill_pitfall)."""
        return await cfd_audit_run_tool(None, action=action, params=params)

    @mcp.tool(name="cfd_audit_figure")
    async def cfd_audit_figure(action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Audit or compose publication figures (audit_figure_vision, compose_publication_figure)."""
        return await cfd_audit_figure_tool(None, action=action, params=params)

    @mcp.tool(name="inspect_case_fast")
    def inspect_case_fast_entry(
        cas_path: str,
        dat_path: str | None = None,
    ) -> dict[str, Any]:
        """Zero-license millisecond CaseFile + DataFile metadata & variable reader."""
        return inspect_case_fast(cas_path=cas_path, dat_path=dat_path)

    @mcp.tool(name="audit_mesh_h5")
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

    @mcp.tool(name="dpf_probe_results")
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

    @mcp.tool(name="render_case_figure")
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

    @mcp.tool(name="render_xy_plot")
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

    @mcp.tool(name="distill_pitfall")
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

    @mcp.tool(name="compose_publication_figure")
    def compose_pub_figure(
        spec: dict[str, Any],
        out_dir: str,
        journal: str = "nature_double",
        max_autofix: int = 2,
    ) -> dict[str, Any]:
        """Closed-loop publication figure composer + 4-Pass/Vision audit + autofix."""
        return compose_publication_figure(
            spec=spec,
            out_dir=out_dir,
            journal=journal,
            max_autofix=max_autofix,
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
