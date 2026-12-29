"""Unified CLI entrypoint (`omp-fluent`) — M0 walking skeleton."""
from __future__ import annotations

import json
import sqlite3
import os
import shutil
import sys
from pathlib import Path
from typing import Sequence

from omp_platform.memory import MemoryError, MemoryStore, promote_candidate, resolve_default_memory_root
from omp_platform.memory.context import open_memory
from omp_platform.memory.orchestrator import STAGES, recommend
from omp_platform.post import build_offline_report, check_report_sync
from omp_platform.post.outcomes import project_result, wire_result
from omp_platform.project import (
    ArtifactView,
    CleanupError,
    ProjectError,
    check_project,
    cleanup_run,
    init_project,
    init_project_run,
    promote_geometry,
    register_input_file,
)
from omp_platform.project.manager import init_run_at_path
from omp_platform.store import RunStore, RunStoreError
from omp_platform.utils import probe_module_status as _probe_module
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict
from pyfluent_mcp_compat.backends import FakeFluentBackend
from pyfluent_mcp_compat.profile import (
    DEFAULT_PROFILE, PROFILES_ROOT, generate_host_profile_bundle, generate_profile, profile_status, verify_profile,
)
from pyfluent_mcp_compat.server import OmpMcpServer

from . import __version__
from .cli_parser import build_parser
from .config import load_config, merge_update_config


def _path_exists_dir(raw: str | None) -> bool:
    return bool(raw and Path(raw).expanduser().is_dir())


def _path_exists_exe(raw: str | None) -> bool:
    if not raw:
        return False
    p = Path(raw).expanduser()
    return p.is_file() or bool(shutil.which(raw))


def run_doctor(*, config_path: Path | None = None) -> dict[str, object]:
    cfg = load_config(config_path)
    ansys_root = cfg.ansys_root or os.environ.get("AWP_ROOT242")
    pvpython_bin = cfg.pvpython or shutil.which("pvpython")
    freecad_bin = cfg.freecad_exe or shutil.which("freecadcmd")
    ansys_ok = _path_exists_dir(ansys_root)
    pv_ok = _path_exists_exe(pvpython_bin)
    fc_ok = _path_exists_exe(freecad_bin)
    checks = [
        {"name": "python", "status": "OK", "detail": sys.version.split()[0]},
        {"name": "sqlite3", "status": "OK", "detail": _probe_module("sqlite3")},
        {"name": "mcp_sdk", "status": _probe_module("mcp"), "detail": "official mcp Python SDK"},
        {"name": "pydantic", "status": _probe_module("pydantic"), "detail": "Pydantic v2 contracts"},
        {"name": "ansys_fluent_core", "status": _probe_module("ansys.fluent.core"), "detail": "optional [fluent]"},
        {"name": "pyvista", "status": _probe_module("pyvista"), "detail": "optional [figures]"},
        {
            "name": "ansys_v242_root",
            "status": "available" if ansys_ok else "unavailable",
            "detail": (
                "config.toml or AWP_ROOT242 env var"
                if ansys_ok or not ansys_root
                else f"configured path not found: {ansys_root}"
            ),
        },
        {
            "name": "paraview_pvpython",
            "status": "available" if pv_ok else "unavailable",
            "detail": (
                "optional ParaView pvpython (config.toml or PATH)"
                if pv_ok or not pvpython_bin
                else f"configured executable not found: {pvpython_bin}"
            ),
        },
        {
            "name": "freecad_cmd",
            "status": "available" if fc_ok else "unavailable",
            "detail": (
                "optional FreeCAD headless CLI (config.toml or PATH)"
                if fc_ok or not freecad_bin
                else f"configured executable not found: {freecad_bin}"
            ),
        },
    ]
    # Core offline capability works without Fluent; missing optional adapters report DEGRADED, never FAIL
    fluent_ready = any(c["name"] == "ansys_v242_root" and c["status"] == "available" for c in checks)
    overall = "OK" if fluent_ready else "DEGRADED"
    return {
        "schema_version": 1,
        "package": "omp-fluent-mcp",
        "version": __version__,
        "overall": overall,
        "checks": checks,
    }


def run_walk_m0(run_dir: Path) -> dict[str, object]:
    """Execute the complete M0 vertical slice end-to-end on the offline fake backend autonomously."""
    doc = run_doctor()
    srv = OmpMcpServer(backend=FakeFluentBackend())
    srv.call_tool("create_run", {"run_dir": str(run_dir), "decision": "M0 vertical slice verification"})
    srv.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "frame"})
    store = RunStore(run_dir)
    active_grant = store.get_active_grant()

    conn = srv.call_tool("connect", {})
    before = srv.backend.read_state()
    srv.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "solve"})
    patch = {"boundary": "inlet", "velocity_m_s": 2.5, "iterations": 10}
    preview = srv.call_tool("cfd_transaction", {"run_dir": str(run_dir), "dry_run": True, "patch": patch})
    tx_res = srv.call_tool(
        "cfd_transaction",
        {
            "run_dir": str(run_dir),
            "dry_run": False,
            "idempotency_key": "m0-tx-001",
            "patch": patch,
            "preview_sha256": preview["preview_sha256"],
        },
    )
    snapshot = srv.call_tool("solve_control", {"run_dir": str(run_dir), "action": "save_reload"})
    saved = srv.call_tool("cfd_transaction", {
        "run_dir": str(run_dir), "patch": snapshot["patch"],
        "preview_sha256": snapshot["preview_sha256"], "idempotency_key": "m0-snapshot-001",
    })
    disc = srv.call_tool("disconnect", {})
    srv.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "deliver"})
    report = srv.call_tool("report_build", {"run_dir": str(run_dir)})
    return {
        "schema_version": 1,
        "doctor_overall": doc["overall"],
        "grant": active_grant,
        "connected": conn,
        "before_state": before,
        "transaction": tx_res,
        "save_reload": saved,
        "disconnected": disc,
        "report": report,
    }


def _emit_json(payload: object, *, stream: object | None = None) -> None:
    target = stream if stream is not None else sys.stdout
    payload = wire_result(payload)
    text = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)
    try:
        print(text, file=target)  # type: ignore[arg-type]
    except UnicodeEncodeError:
        print(json.dumps(payload, ensure_ascii=True, indent=2, allow_nan=False), file=target)  # type: ignore[arg-type]


def main(argv: Sequence[str] | None = None, *, profile_solver=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    args = build_parser().parse_args(argv)
    from .cli_handlers import dispatch_extended_command

    def emit_error(payload):
        contract = None
        if args.command in ('ingest-run', 'mesh-check', 'reopen-check', 'inspect-artifacts'):
            contract = args.command
        elif args.command == 'build-report':
            contract = 'build-report --check' if args.check else 'build-report'
        elif args.command == 'solve' and args.solve_cmd in ('run', 'submit'):
            contract = 'solve ' + args.solve_cmd
        elif args.command == 'gate' and args.gate_cmd == 'approve':
            contract = 'gate approve'
        elif args.command == 'profile' and args.prof_cmd == 'qualify':
            contract = 'profile qualify'
        _emit_json(project_result(contract, payload) if contract else payload, stream=sys.stderr)

    try:
        ext_rc = dispatch_extended_command(args, _emit_json)
        if ext_rc is not None:
            return ext_rc
    except (RunStoreError, ValueError, FileNotFoundError) as exc:
        emit_error(dict(status="error", error_code=type(exc).__name__, message=str(exc)))
        return 1
    if args.command == "doctor":
        rep = run_doctor(config_path=args.config_path)
        if args.check_license:
            from pyfluent_mcp_compat.license_probe import check_license
            from .cli_ops import task_store

            cfg = load_config(args.config_path)
            try:
                store = task_store(args.run_dir) if args.run_dir else None
                rep["license_probe"] = check_license(ansys_root=cfg.ansys_root, license_file=cfg.license_file, store=store)
            except (ProjectError, OSError, ValueError, RunStoreError) as exc:
                rep["license_probe"] = dict(status=Verdict.UNKNOWN.value, stage=getattr(exc, "code", type(exc).__name__))
            if rep["license_probe"]["status"] != "PROBE_PASS":
                rep["overall"] = "DEGRADED"
        _emit_json(rep)
        return 1 if args.check_license and rep["license_probe"]["status"] != "PROBE_PASS" else 0
    if args.command == "config":
        updates = {
            "ansys_root": args.ansys_root,
            "license_file": args.license_file,
            "profile_dir": args.profile_dir,
            "workspace_root": args.workspace_root,
            "dpf_python": args.dpf_python,
            "workbench_python": args.workbench_python,
            "gmsh_python": args.gmsh_python,
            "pvpython": args.pvpython,
            "freecad_exe": args.freecad_exe,
        }
        res = merge_update_config(
            config_path=args.config_path,
            updates=updates,
            clear_fields=args.clear_fields,
            reset=args.reset,
            dry_run=args.dry_run,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    try:
        if args.command == "init-project":
            res = init_project(
                args.projects_root,
                args.slug,
                title=args.title,
                physics_regime=args.physics_regime,
            )
            if args.prompt_file is not None:
                res["registered_prompt"] = register_input_file(
                    res["project_dir"],
                    args.prompt_file,
                    category="prompts",
                )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        if args.command == "register-input":
            res = register_input_file(
                args.project_dir,
                args.src_file,
                category=args.category,
                target_name=args.target_name,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        if args.command == 'check-project':
            _emit_json(check_project(args.project_dir))
            return 0
        if args.command == "init-run":
            limits = {k: value for k in ('execution_seconds', 'wall_seconds', 'core_seconds', 'recoveries')
                      if (value := getattr(args, 'task_' + k)) is not None}
            if args.budget_postprocess:
                limits['include_postprocess'] = True
            if args.project_dir is not None:
                res = init_project_run(
                    args.project_dir,
                    decision=args.decision,
                    run_id=args.run_id,
                    from_parent=args.from_parent,
                    parent_checkpoint_rel=args.parent_checkpoint,
                    independent_source=json.loads(args.independent_source.read_bytes()) if args.independent_source else None,
                    task_budget=limits or None,
                )
                print(json.dumps(res, ensure_ascii=False, indent=2))
                return 0
            if args.independent_source or limits:
                raise RunStoreError("project_required_for_task_source")
            if args.run_dir is None:
                print(json.dumps({"status": "error", "error_code": "missing_run_dir"}), file=sys.stderr)
                return 2
            meta = init_run_at_path(args.run_dir, decision=args.decision, run_id=args.run_id,
                                    from_parent=args.from_parent, parent_checkpoint_rel=args.parent_checkpoint)["run_meta"]
            print(json.dumps(meta, ensure_ascii=False, indent=2))
            return 0
        if args.command == "promote-geometry":
            res = promote_geometry(
                args.project_dir,
                args.draft_path,
                dimension_check_path=args.dim_check,
                operator=args.operator,
                target_name=args.target_name,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        if args.command == "cleanup-run":
            if args.apply and not RunStore(args.run_dir).allows_write("deliver"):
                raise CleanupError("permission_denied", "An active deliver scope is required for cleanup.")
            res = cleanup_run(
                args.run_dir,
                dry_run=not args.apply,
                keep_latest_checkpoints=args.keep_latest,
                target_free_gb=args.target_free_gb,
                obsolete_segments=args.obsolete_segments,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res["verdict"] == MECHANICAL_MAX_VERDICT.value else 2
        if args.command == "inspect-artifacts":
            view = ArtifactView(args.run_dir)
            out = view.inspect(role=args.role, verify_hashes=args.verify_hashes)
            result = project_result("inspect-artifacts", {"status": "ok", **out})
            _emit_json(result)
            return 0 if result["command_outcome"]["met"] else 1
        if args.command == "memory":
            mem_root = args.memory_root if getattr(args, "memory_root", None) else resolve_default_memory_root()
            if args.mem_cmd == "index" and (args.project_overlay is not None or args.project_slug is not None):
                from omp_platform.memory.context import resolve_user_overlay

                if args.run_dir or args.project_dir:
                    raise MemoryError("ambiguous_memory_scope", "Pick one project scope")
                store = MemoryStore(
                    mem_root,
                    user_overlay=resolve_user_overlay(args.user_overlay),
                    project_overlay=args.project_overlay,
                    project_slug=args.project_slug,
                )
                _emit_json(store.build_l0_index())
                return 0
            if args.mem_cmd != "promote-pitfall":
                context = open_memory(mem_root, project_dir=args.project_dir,
                                      run=RunStore(args.run_dir) if args.run_dir else None,
                                      user_overlay=getattr(args, "user_overlay", None))
                store = context.cards
            if args.mem_cmd == "index":
                _emit_json(store.build_l0_index())
                return 0
            if args.mem_cmd == "recall":
                if ((args.project_dir or args.run_dir) and args.stage in STAGES.values()
                        and args.ranking == "hybrid" and not (args.query or args.tags or args.kind)):
                    _emit_json(recommend(context, args.stage, top_k=args.top_k)["items"])
                    return 0
                res = store.recall_l1(
                    ranking=args.ranking,
                    context=context.task,
                    stage=args.stage,
                    tags=args.tags,
                    kind=args.kind,
                    query=args.query,
                    top_k=args.top_k,
                )
                _emit_json(res)
                return 0
            if args.mem_cmd == "read":
                _emit_json(store.read_l2(args.card_id))
                return 0
            if args.mem_cmd == "pitfalls":
                res = store.recall_pitfalls(
                    context=context.task,
                    error_text=args.error_text,
                    code_snippet=args.code_snippet,
                    solver_type=args.solver_type,
                    turbulence=args.turbulence,
                    error_code=args.error_code,
                    top_k=args.top_k,
                )
                _emit_json(res)
                return 0
            if args.mem_cmd == "promote-pitfall":
                res = promote_candidate(
                    candidate_path=args.candidate_path,
                    run_dir=args.run_dir,
                    target_pitfalls_dir=args.target_dir,
                    pitfall_id=args.pitfall_id,
                    reviewer=args.reviewer,
                    remove_candidate=not args.keep_candidate,
                )
                _emit_json(res)
                return 0
        if args.command == "profile":
            if args.prof_cmd == "generate":
                options = dict(
                    ansys_root=args.ansys_root,
                    expected_tools_path=args.expected_tools,
                    build_id=args.build_id,
                    product_version=args.product_version,
                    service_pack=args.service_pack,
                )
                default = args.out_dir == DEFAULT_PROFILE.parent
                res = generate_host_profile_bundle(PROFILES_ROOT if default else args.out_dir,
                                                   solver=profile_solver, **options)
                # Keep existing SP0 consumers working. Never replace their lock with a different SP.
                if not default or args.service_pack == 0:
                    legacy = generate_profile(args.out_dir, **options)
                    res["legacy_lock_path"] = legacy["lock_path"]
                print(json.dumps(res, ensure_ascii=False, indent=2))
                return 0
            if args.prof_cmd == 'qualify':
                from pyfluent_mcp_compat.operation_qualification import qualify_operations
                result = qualify_operations(args.lock_path, args.runs, publish=args.publish, delegated=args.delegated)
                res = project_result("profile qualify", result)
                _emit_json(res)
                return 0 if res["command_outcome"]["met"] else 1
            if args.prof_cmd == 'regress':
                from pyfluent_mcp_compat.regional_qualification import regression
                if args.publish and not args.runs:
                    raise ValueError('--publish requires explicit Run paths')
                res = regression(args.lock_path, args.runs, publish=args.publish)
                _emit_json(res)
                return 0 if res['verdict'] == MECHANICAL_MAX_VERDICT.value else 1
            if args.prof_cmd == "verify":
                res = verify_profile(args.lock_path, expected_tools_path=args.expected_tools,
                                     require_operations=tuple(args.require_operation), require_regional=tuple(args.require_regional))
                print(json.dumps(res, ensure_ascii=False, indent=2))
                return 0 if res.get("verdict") == MECHANICAL_MAX_VERDICT.value else 1
            if args.prof_cmd == "status":
                res = profile_status(args.lock_path)
                print(json.dumps(res, ensure_ascii=False, indent=2))
                return 0
        if args.command == 'stop-task':
            from .cli_ops import task_store
            result = task_store(args.run_dir).revoke_active_grant(reason=args.reason, stop_scope=args.scope)
            _emit_json(result)
            return 0
        if args.command == 'lock-readonly':
            result = RunStore(args.run_dir).lock_read_only(reason=args.reason, operator=args.operator)
            _emit_json(result)
            return 0
        if args.command == 'run':
            from omp_fluent_mcp.cli_ops import handle_run_pipeline

            res = handle_run_pipeline(
                args.target,
                run_id=args.run_id,
                decision=args.decision,
                until=args.until,
                backend_mode=args.backend,
                prepare_cad=not args.no_prepare_cad,
                disk_reference=args.disk_reference,
                prune_obsolete=args.prune_obsolete_segments,
            )
            _emit_json(res)
            return 0 if res.get("status") == "ok" else 2
        if args.command == "solve" and args.solve_cmd == "submit":
            from omp_fluent_mcp.cli_ops import handle_solve_submit

            res = project_result("solve submit", handle_solve_submit(
                args.run_dir, backend_mode=args.backend, task_scope=args.task_scope))
            _emit_json(res)
            return 0 if res["command_outcome"]["met"] else 1
        if args.command == "solve" and args.solve_cmd == "disk-plan":
            from omp_platform.project.disk_plan import plan_disk

            res = plan_disk(args.run_dir, args.reference)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res["fits_frequent"] else 2
        if args.command == "solve" and args.solve_cmd == "run":
            from omp_fluent_mcp.cli_ops import handle_solve_run

            res = handle_solve_run(args.run_dir, disk_reference=args.disk_reference,
                                   prune_obsolete=args.prune_obsolete_segments)
            _emit_json(res)
            if "cleanup_error" in res or "delivery_error" in res:
                return 2
            return 0 if res["command_outcome"]["met"] else 1
        if args.command == "gate" and args.gate_cmd == "approve":
            from omp_fluent_mcp.cli_ops import handle_gate_approve

            _emit_json(project_result("gate approve", handle_gate_approve(args), store=RunStore(args.run_dir), depth="full"))
            return 0
        if args.command == 'reconcile-execution':
            from omp_fluent_mcp.cli_ops import task_store

            _emit_json(task_store(args.run_dir).reconcile_execution(args.attempt))
            return 0
        if args.command == 'settle-usage':
            from omp_fluent_mcp.cli_ops import task_store

            _emit_json(task_store(args.run_dir).settle_usage(args.attempt, operator=args.operator))
            return 0
        if args.command == "recover-tx":
            from omp_fluent_mcp.cli_ops import handle_recover_tx

            print(json.dumps(handle_recover_tx(args), ensure_ascii=False, indent=2))
            return 0
        if args.command == "build-report":
            if args.check:
                result = check_report_sync(args.run_dir, report_md_path=args.report, manifest_path=args.manifest)
            else:
                result = build_offline_report(args.run_dir)
            store = RunStore(args.run_dir)
            res = project_result("build-report --check" if args.check else "build-report", result,
                                 store=store if store.db_path.is_file() else None, depth="full")
            _emit_json(res)
            return 0 if res["command_outcome"]["met"] else 1
        if args.command == "upgrade-spec":
            from omp_platform.security import atomic_write_text
            from omp_platform.tx.spec_upgrade import upgrade_v2_to_v3

            src_p = args.input_spec.resolve()
            dst_p = args.out_spec.resolve()
            if src_p == dst_p:
                raise ValueError("upgrade-spec refuses to overwrite input spec in-place")
            raw_v2 = json.loads(src_p.read_text(encoding="utf-8"))
            upgraded = upgrade_v2_to_v3(
                raw_v2,
                region_zone=args.region_zone,
                characteristic_length_m=args.characteristic_length_m,
            )
            atomic_write_text(dst_p, json.dumps(upgraded, indent=2, ensure_ascii=False, allow_nan=False) + "\n")
            print(json.dumps({"status": "ok", "input": str(src_p), "output": str(dst_p), "schema_version": 3}, ensure_ascii=False, indent=2))
            return 0
        if args.command in {'rebuild-projections', 'recover-publication'}:
            from omp_platform.store._publish_files import recover_publication
            store = RunStore(args.run_dir)
            if args.command == 'recover-publication':
                recovered = recover_publication(store)
                _emit_json(dict(status='ok', restored=recovered, unresolved=store.has_unresolved_transactions()))
                return 0
            published = store.export_projections()
            _emit_json(dict(status='ok' if published else 'superseded', published=published))
            return 0 if published else 1
        if args.command == "audit-run":
            from omp_platform.store import audit_run_integrity

            res = audit_run_integrity(args.run_dir)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res.get("status") == "ok" else 1
        if args.command == "check-cad":
            from omp_platform.security import AstSecurityError, validate_cad_script

            sp = args.script_path.resolve()
            if not sp.is_file():
                raise FileNotFoundError(f"CAD script not found: {sp}")
            try:
                validate_cad_script(sp.read_text(encoding="utf-8"))
                print(json.dumps({"status": "ok", "script": str(sp), "verdict": MECHANICAL_MAX_VERDICT.value}, ensure_ascii=False, indent=2))
                return 0
            except AstSecurityError as exc:
                print(json.dumps({"status": "blocked", "script": str(sp), "reason": str(exc)}, ensure_ascii=False, indent=2))
                return 1
        if args.command == "walk-m0":
            res = run_walk_m0(args.run_dir)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
    except ProjectError as exc:
        emit_error(exc.as_dict())
        return 1
    except (CleanupError, MemoryError) as exc:
        emit_error(dict(status="error", error_code=exc.code, message=str(exc)))
        return 1
    except (RunStoreError, ValueError, OSError, sqlite3.Error) as exc:
        emit_error(dict(status="error", error_code=type(exc).__name__, message=str(exc)))
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
