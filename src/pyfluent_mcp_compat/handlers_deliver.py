"""Extracted L5 delivery-layer tool handlers for OmpMcpServer."""
from __future__ import annotations

import base64
import hashlib
import io
import json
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
from omp_platform.store import RunStore, RunStoreError, sha256_file
from omp_platform.verdicts import Verdict
from omp_platform.viz import audit_figure_manifest, check_image_content, render_figure_contract

from .profile import DEFAULT_PROFILE, capability_matrix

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


def _standalone_quarantine(server: OmpMcpServer, folder: Path) -> bool:
    """A custom quarantine must not borrow a Run or project namespace."""
    if folder.name.casefold() != "candidates" or any(
            part.casefold() in {"input", "inputs", ".evidence"} for part in folder.parts):
        return False
    roots = tuple(Path(root).resolve() for root in server.allowed_roots or ())
    for parent in folder.parents:
        if roots and not any(parent.is_relative_to(root) for root in roots):
            break
        if (parent / ".evidence/state.db").is_file() or (parent / "project.json").is_file():
            return False
    return True


def figure_preview(server, args, result):
    """Return bytes only to the current invocation, never to a ledger or JSON payload."""
    result["image_attached"] = False
    if result.get("status") not in {"ok", "rendered"}:
        return None
    try:
        from PIL import Image

        expected = result.get("image_sha256") or result.get("sha256")
        if "manifest_path" in args:
            manifest = server._confine(args["manifest_path"], must_exist=True)
            entries = json.loads(manifest.read_bytes())["figures"]
            entry = next(e for e in entries if e.get("image_rel_path"))
            path = resolve_confined_path(manifest.parent / entry["image_rel_path"], [manifest.parent], must_exist=True)
            expected = entry["image_sha256"]
            if path.suffix.lower() != ".png" or not expected:
                return None
        elif "figure_path" in args:
            path = server._confine(args["figure_path"], must_exist=True)
        else:
            root = server._confine(args["run_dir"], must_exist=True)
            path = resolve_confined_path(result["image_path"], [root], must_exist=True)
        if not path.is_file() or path.stat().st_size > 64 * 1024**2:
            return None
        raw = path.read_bytes()
        if expected and hashlib.sha256(raw).hexdigest() != expected:
            return None
        with Image.open(io.BytesIO(raw)) as source:
            if source.width * source.height > 40_000_000:
                return None
            source.thumbnail((1024, 1024))
            image = source.convert("RGB")
        image.info.clear()
        while True:
            buf = io.BytesIO()
            image.save(buf, format="PNG")
            if buf.tell() <= 768 * 1024:  # At most 1 MiB on the base64 wire.
                result.update(image_attached=True, preview_size=list(image.size), preview_bytes=buf.tell())
                return base64.b64encode(buf.getvalue()).decode("ascii")
            image.thumbnail((max(1, image.width // 2), max(1, image.height // 2)))
    except Exception:
        # Optional previews (including decoder failures) cannot invalidate an audit or a committed render.
        return None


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
        fig_id = args["figure_id"]
        backend = args.get("backend", "auto").strip().lower()
        template = args.get("template", "contour_2d")
        preset = args.get("preset", "thesis-cn")
        if fig_id.startswith("explore-"):
            from omp_platform.viz.renderer import render_exploratory_figure_contract

            store.require_external_clear(continuing=True)
            recipe = server._render(store, render_exploratory_figure_contract,
                store.run_dir,
                figure_id=fig_id,
                template=template,
                backend=backend,
                preset=preset,
            )
            return dict(recipe, image_rendered=False)
        # Planned controlled templates have already been dispatched to render_solution.
        if store.get_kv('spec_snapshot_sha256'):
            return dict(status='unavailable', reason='unplanned_template_or_backend', image_rendered=False)
        return server._render(store, render_figure_contract,
            store.run_dir,
            figure_id=fig_id,
            template=template,
            backend=backend,
            preset=preset,
        )

    if name == "figure_audit":
        if args.get("manifest_path"):
            safe_m = server._confine(args["manifest_path"], must_exist=True)
            return {"status": "ok", **audit_figure_manifest(safe_m, allowed_roots=server.allowed_roots)}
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
        except ImportError:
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
        grant = store.get_active_grant()
        decisions = args.get("memory_decisions", [])
        learning: dict[str, Any] = dict(status="ineligible", items=[])
        if decisions and not grant:
            return {"status": "error", "error_code": "permission_denied",
                    "message": "Recording memory decisions requires an active deliver Grant."}
        if decisions or store.get_kv("spec_snapshot_sha256"):
            try:
                scope = open_memory(server.memory_root, run=store, allowed_roots=server.allowed_roots)
            except (OSError, ValueError, RuntimeError) as exc:
                if decisions:
                    return dict(status="error", error_code=getattr(exc, "code", "memory_context_unavailable"))
                learning = dict(status="unavailable", items=[])
            else:
                if decisions:
                    validated = validate_decisions(scope.cards, decisions)
                    store.require_current_grant(grant["grant_id"], ["deliver"])
                    store.record_memory_decisions(validated)
                try:
                    learning = learn_on_delivery(store, scope)
                except (OSError, ValueError, RuntimeError, KeyError, IndexError, TypeError, sqlite3.Error) as exc:
                    learning = dict(status="unavailable", items=[], error_code=getattr(exc, "code", "invalid_evidence"))
        return dict(build_offline_report(store.run_dir, grant_id=grant['grant_id'] if grant else None),
                    memory_learning=learning)

    if name == "approve_gate":
        if store is None:
            return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
        requested = args["verdict"].strip()
        verdict_enum = Verdict(requested)
        gate_id = args["gate_id"]
        current = None
        if (gate_id == 'environment' and verdict_enum == Verdict.EVIDENCE_COMPLETE) or verdict_enum == Verdict.PASS:
            spec = store.verify_spec_snapshot_integrity().get('spec') or {}
            if spec.get('source'):
                current = capability_matrix(DEFAULT_PROFILE, dimension=spec['source']['dimension'],
                                            mode='solver', backend_status=server.backend.backend_status)
        try:
            res = store.set_gate(gate_id=gate_id, verdict=verdict_enum, current_profile=current,
                                 reason=args["reason"])
        except RunStoreError as exc:
            return dict(status='error', error_code=str(exc) if str(exc).isidentifier() else 'gate_blocked')
        return {"status": "ok", "gate": res}

    if name == "cleanup_run":
        if store is None:
            return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
        dry_run = args.get("dry_run", True)
        if not dry_run:
            denied = server._require_authorized_write(
                store,
                required_action="deliver",
                tool_name="cleanup_run",
                block_when_interrupted=True,
            )
            if denied is not None:
                return denied
        integrity = store.verify_spec_snapshot_integrity()
        if error := server._snapshot_error(store, integrity):
            return error
        if not dry_run:
            store.require_task_not_stopped(integrity)
            store.require_external_clear()
        return cleanup_run(
            store.run_dir,
            dry_run=dry_run,
            keep_latest_checkpoints=args.get("keep_latest_checkpoints", 1),
        )

    if name == "distill_pitfall":
        if store is None:
            return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
        project_bound = store.run_dir.parent.name == "runs" and store.get_kv("spec_snapshot_sha256")
        if project_bound:
            scope = open_memory(server.memory_root, run=store, allowed_roots=server.allowed_roots)
            if not scope.project:
                raise MemoryError("invalid_memory_scope", "Expected a project-bound run")
            project = store.run_dir.parent.parent
            default_cand = resolve_confined_path(project / "memory/candidates", [project])
        else:
            default_cand = resolve_confined_path(server.memory_root / "candidates", [server.memory_root])
        cand_dir = server._confine(args.get("candidates_dir", default_cand))
        if not (cand_dir == default_cand if project_bound else _standalone_quarantine(server, cand_dir)):
            return {
                "status": "error",
                "error_code": "path_security_error",
                "next_step": "Use the Run's project quarantine or a standalone candidates/ outside project and Run data.",
            }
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
