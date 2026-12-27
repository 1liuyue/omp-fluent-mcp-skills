"""Extracted L5 delivery-layer tool handlers for OmpMcpServer."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omp_platform.memory import MemoryError, distill_candidate
from omp_platform.memory.context import open_memory
from omp_platform.memory.history import validate_decisions
from omp_platform.memory.learning import learn_on_delivery
from omp_platform.post import build_offline_report
from omp_platform.project import cleanup_run
from omp_platform.security import resolve_confined_path
from omp_platform.store import RunStore, sha256_file
from omp_platform.verdicts import Verdict
from omp_platform.viz import audit_figure_manifest, check_image_content, render_figure_contract

if TYPE_CHECKING:
    from .server import OmpMcpServer

DELIVER_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "figure_render",
        "figure_audit",
        "report_build",
        "approve_gate",
        "cleanup_run",
        "distill_pitfall",
    }
)


def handle_deliver_tool(
    server: OmpMcpServer,
    name: str,
    args: dict[str, Any],
    store: RunStore | None,
) -> dict[str, Any]:
    """Handle L5 delivery/post-audit tools cleanly outside the main server dispatch waterfall."""
    if name == "figure_render":
        if store is None:
            return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
        fig_id = str(args["figure_id"])
        backend = str(args.get("backend", "auto")).strip().lower()
        template = str(args.get("template") or "contour_2d")
        preset = str(args.get("preset") or "thesis-cn")
        if fig_id.startswith("explore-"):
            from omp_platform.viz.renderer import render_exploratory_figure_contract

            return render_exploratory_figure_contract(
                store.run_dir,
                figure_id=fig_id,
                template=template,
                backend=backend,
                preset=preset,
            )
        res = render_figure_contract(
            store.run_dir,
            figure_id=fig_id,
            template=template,
            backend=backend,
            preset=preset,
        )
        registered: list[dict[str, Any]] = []
        for key, role in (("recipe_path", "figure_recipe"), ("manifest_path", "figure_manifest"), ("image_path", "figure_image")):
            p_str = res.get(key)
            if p_str and Path(p_str).is_file():
                registered.append(store.register_artifact(path=Path(p_str), role=role, producer="figure_render"))
        if registered:
            res["artifacts"] = registered
        return res

    if name == "figure_audit":
        if args.get("manifest_path"):
            safe_m = server._confine(args["manifest_path"], must_exist=True)
            return {"status": "ok", **audit_figure_manifest(safe_m)}
        fig_path = server._confine(args["figure_path"], must_exist=True) if args.get("figure_path") else None
        if fig_path is None or not fig_path.is_file():
            return {"status": "ok", "verdict": Verdict.UNKNOWN.value, "reason": "figure_missing"}
        size_bytes = fig_path.stat().st_size
        file_sha = sha256_file(fig_path)
        if size_bytes == 0:
            return {
                "status": "ok",
                "verdict": Verdict.FAIL.value,
                "reason": "empty_figure_file",
                "path_name": fig_path.name,
                "size_bytes": 0,
                "sha256": file_sha,
            }
        try:
            import numpy as np
            from PIL import Image  # type: ignore[import-not-found]
        except Exception:
            return {
                "status": "ok",
                "verdict": Verdict.UNKNOWN.value,
                "reason": "pillow_not_installed_for_pixel_qc",
                "path_name": fig_path.name,
                "size_bytes": size_bytes,
                "sha256": file_sha,
            }
        try:
            with Image.open(fig_path) as img:
                rgb = np.asarray(img.convert("RGB"))
        except Exception as exc:
            return {
                "status": "ok",
                "verdict": Verdict.FAIL.value,
                "reason": f"unreadable_or_corrupt_image:{type(exc).__name__}",
                "path_name": fig_path.name,
                "size_bytes": size_bytes,
                "sha256": file_sha,
            }
        qc = check_image_content(rgb)
        return {
            "status": "ok",
            "verdict": qc["verdict"],
            "reason": qc.get("reason"),
            "path_name": fig_path.name,
            "size_bytes": size_bytes,
            "sha256": file_sha,
            "qc": qc,
        }

    if name == "report_build":
        if store is None:
            return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
        decisions = args.get("memory_decisions", [])
        learning: dict[str, Any] = dict(status="ineligible", items=[])
        if decisions or store.get_kv("spec_snapshot_sha256"):
            denied = server._require_authorized_write(store, required_action="deliver", tool_name=name)
            if denied:
                return denied
            try:
                scope = open_memory(server.memory_root, run=store, allowed_roots=server.allowed_roots)
            except (OSError, ValueError, RuntimeError) as exc:
                if decisions:
                    return dict(status="error", error_code=getattr(exc, "code", "memory_context_unavailable"))
                learning = dict(status="unavailable", items=[])
            else:
                if decisions:
                    store.record_memory_decisions(validate_decisions(scope.cards, decisions))
                try:
                    learning = learn_on_delivery(store, scope)
                except (OSError, ValueError, RuntimeError, KeyError, IndexError, TypeError, sqlite3.Error) as exc:
                    learning = dict(status="unavailable", items=[], error_code=getattr(exc, "code", "invalid_evidence"))
        return dict(build_offline_report(store.run_dir), memory_learning=learning)

    if name == "approve_gate":
        if store is None:
            return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
        requested = str(args["verdict"]).strip()
        if requested in {Verdict.PASS.value, Verdict.FAIL_ACCEPTED.value}:
            return {
                "status": "error",
                "error_code": "self_approval_forbidden",
                "message": (
                    f"MCP cannot issue human sign-off verdict {requested!r}; "
                    "mechanical max is EVIDENCE-COMPLETE. Use out-of-band CLI sign-off."
                ),
            }
        verdict_enum = Verdict(requested)
        res = store.set_gate(
            gate_id=str(args["gate_id"]),
            verdict=verdict_enum,
            reason=str(args.get("reason", "mcp_mechanical_update")),
        )
        return {"status": "ok", "gate": res}

    if name == "cleanup_run":
        if store is None:
            return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
        dry_run = args.get("dry_run", True)
        if type(dry_run) is not bool:
            return {"status": "error", "error_code": "invalid_cleanup_policy"}
        if not dry_run:
            denied = server._require_authorized_write(
                store,
                required_action="deliver",
                tool_name="cleanup_run",
                block_when_interrupted=True,
            )
            if denied is not None:
                return denied
        return cleanup_run(
            store.run_dir,
            dry_run=dry_run,
            keep_latest_checkpoints=args.get("keep_latest_checkpoints", 1),
        )

    if name == "distill_pitfall":
        if store is None:
            return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
        if store.has_unresolved_transactions():
            return {"status": "error", "error_code": "writes_frozen_interrupted"}
        project_bound = store.run_dir.parent.name == "runs" and store.get_kv("spec_snapshot_sha256")
        if project_bound:
            scope = open_memory(server.memory_root, run=store, allowed_roots=server.allowed_roots)
            if not scope.project:
                raise MemoryError("invalid_memory_scope", "Expected a project-bound run")
            project = store.run_dir.parent.parent
            default_cand = resolve_confined_path(project / "memory/candidates", [project])
        else:
            default_cand = resolve_confined_path(server.memory_root / "candidates", [server.memory_root])
        if args.get("candidates_dir"):
            cand_dir = server._confine(args["candidates_dir"], must_exist=False)
            parts = {p.lower() for p in cand_dir.parts}
            if ("inputs" in parts or cand_dir.name.lower() != "candidates"
                    or (project_bound and cand_dir != default_cand)):
                return {
                    "status": "error",
                    "error_code": "path_security_error",
                    "message": "distill_pitfall may only write inside a quarantine 'candidates/' directory.",
                }
        else:
            cand_dir = default_cand
        res = distill_candidate(
            candidates_dir=cand_dir,
            title=str(args["title"]),
            solver_type=str(args["solver_type"]),
            turbulence=str(args["turbulence"]),
            error_code=str(args["error_code"]),
            symptom_pattern=str(args["symptom_pattern"]),
            minimal_fix=str(args["minimal_fix"]),
            verified_result=str(args["verified_result"]),
            evidence_ref=str(args["evidence_ref"]),
        )
        return {"status": "ok", **res}

    return {"status": "error", "error_code": "unknown_tool", "message": f"Unhandled tool: {name}"}
