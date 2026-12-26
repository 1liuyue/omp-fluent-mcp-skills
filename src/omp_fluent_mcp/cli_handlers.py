"""Extracted CLI subcommand dispatchers for study, meshing, and universal audit commands."""
from __future__ import annotations

import json
import shutil
import sys
from typing import Any, Callable

from omp_platform.project import ProjectError, init_project_run
from omp_platform.security import OobAuthError
from omp_platform.store import RunStore, RunStoreError
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT
from pyfluent_mcp_compat.server import OmpMcpServer

from .config import load_config


def dispatch_extended_command(args: Any, emit_json: Callable[..., None]) -> int | None:
    """Handle study, regional-study, meshing, geometry, and universal CLI subcommands.

    Returns an integer exit code if handled, or None to fall through to core cli.py handlers.
    """
    cmd = args.command

    if cmd == "regional-preflight":
        try:
            from pyfluent_mcp_compat.regional_preflight import regional_preflight
            result = regional_preflight(args.run_dir)
        except (ValueError, OSError, KeyError, TypeError, ImportError, RunStoreError, ProjectError) as exc:
            result = {"status": "blocked", "reason": str(exc)}
        emit_json(result)
        return 0 if result["status"] == "ok" else 2

    if cmd == "vof-native-check":
        try:
            from pyfluent_mcp_compat.vof_native import native_check
            result = native_check(args.run_dir, args.case, data=args.data)
        except (ValueError, OSError, KeyError, TypeError, IndexError, ImportError, RunStoreError, ProjectError) as exc:
            result = {"status": "blocked", "reason": str(exc), "qualified": False}
        emit_json(result)
        return 0 if result["status"] == "ok" else 2

    if cmd == "vof-preview":
        try:
            from omp_platform.post.vof import preview_run
            result = preview_run(args.run_dir, initial_case=args.initial_case, phase_groups=args.phase_groups)
        except (ValueError, OSError, KeyError, TypeError, ImportError, RunStoreError) as exc:
            result = {"status": "blocked", "reason": str(exc)}
        emit_json(result)
        return 0 if result["status"] == "ok" else 2

    if cmd == "continue":
        from omp_platform.project import prepare_continuation_run
        try:
            result = prepare_continuation_run(
                args.run_dir,
                extra_iterations=args.extra_iterations,
                out_project_dir=args.out_project,
                decision=args.decision,
            )
        except (ValueError, KeyError, TypeError, OSError, RunStoreError, ProjectError) as exc:
            result = {"status": "blocked", "reason": str(exc)}
        emit_json(result)
        return 0 if result.get("status") == "ok" else 2

    if cmd == "study":
        from .study import command
        try:
            result = command(args)
        except (ValueError, KeyError, TypeError, OSError, RunStoreError, ProjectError, ImportError, OobAuthError) as exc:
            result = {"status": "blocked", "reason": str(exc)}
        emit_json(result)
        return 0 if result["status"] == "ok" else 2

    if cmd in ("regional-study", "validate-study", "research-report"):
        from omp_platform.post.research_report import build_research_report, verify_artifact_bundle
        from omp_platform.post.study_validation import independent_validation, three_mesh_gci, validate_registered
        from omp_platform.studies.regional_study import evaluate_study, study_from_plan
        try:
            if cmd == "regional-study":
                if args.action == "prepare":
                    if getattr(args, 'csv', False) or getattr(args, 'svg', False):
                        raise ValueError('curve exports require regional-study evaluate')
                    if not args.plan:
                        raise ValueError("--plan required")
                    result = study_from_plan(args.project, args.plan)
                else:
                    if not args.runs:
                        raise ValueError("--runs required")
                    result = evaluate_study(args.runs)
                    if getattr(args, 'csv', False):
                        from omp_platform.studies.performance_curve import curve_csv
                        print(curve_csv(result.get('performance_curve')), end='')
                        return 0
                    if getattr(args, 'svg', False):
                        from omp_platform.viz.performance_curve import curve_svg
                        print(curve_svg(result.get('performance_curve')), end='')
                        return 0
            elif cmd == "validate-study":
                if args.project:
                    result = validate_registered(args.project, args.document, sha256=args.sha256, gci_limit_pct=args.gci_limit_pct)
                else:
                    spec = json.loads(args.document.read_bytes())
                    result = (
                        three_mesh_gci(spec["runs"], spec["metric"], gci_limit_pct=args.gci_limit_pct)
                        if spec.get("kind") == "gci"
                        else independent_validation(spec["checks"])
                    )
            elif args.verify:
                result = verify_artifact_bundle(args.out, args.format or ())
            else:
                if not args.run or not args.spec or not args.out:
                    raise ValueError("Provide RUN --spec and --out, or --verify --out")
                result = build_research_report(args.run, args.spec, args.out, fmt=args.format)
        except (ValueError, KeyError, TypeError, OSError, ImportError, RunStoreError) as exc:
            result = {"status": "blocked", "reason": str(exc)}
        emit_json(result)
        ok_status = (
            result.get("status") == "ok"
            if "status" in result
            else result.get("verdict") == MECHANICAL_MAX_VERDICT.value
            or result.get("all_qualified") is True
            or (cmd == 'regional-study' and result.get('unstarted') is True)
            or result.get("published") is True
            or "files" in result
        )
        return 0 if ok_status else 2

    if cmd in ("mesh-build", "mesh-derive", "mesh-compare", "mesh-estimate", "mesh-layers", "mesh-regional", "mesh-planar", "udf-source"):
        from omp_platform.meshing.feedback import design_boundary_layer
        from omp_platform.meshing.refinement import compare_trials, resource_envelope
        try:
            if cmd == "udf-source":
                from omp_platform.tx.udf import compiler_probe, emit_source
                result = (
                    emit_source(args.project, args.recipe, args.out)
                    if any((args.project, args.recipe, args.out))
                    else compiler_probe()
                )
            elif cmd == "mesh-planar":
                from omp_platform.meshing.planar import prepare_planar
                result = prepare_planar(args.recipe, args.project, args.prompt, args.output)
            elif cmd == "mesh-regional":
                from omp_platform.meshing.regional import prepare_regional_mesh
                result = prepare_regional_mesh(args.project_dir, recipe_path=args.recipe, child=args.child, inspect=args.inspect)
            elif cmd == "mesh-layers":
                result = design_boundary_layer(**json.loads(args.config.read_bytes()))
            elif cmd == "mesh-estimate":
                result = resource_envelope(args.runs, args.cells, stage=args.stage)
            elif cmd == "mesh-compare":
                result = compare_trials(*(RunStore(p) for p in args.runs))
            else:
                run = args.run_dir.resolve(strict=True)
                if run.parent.name != "runs":
                    raise ValueError("project run required")
                if cmd == "mesh-derive":
                    result = init_project_run(
                        run.parent.parent,
                        decision="Verified mesh feedback",
                        run_id=args.child_id,
                        from_parent=run.name,
                        parent_checkpoint_rel="solve/final/final.dat.h5",
                        remesh=True,
                        refinement_field=args.field,
                        mesh_method=args.method,
                        flow_axis=args.axis,
                    )
                else:
                    server = OmpMcpServer(backend_mode="pyfluent", allowed_roots=[run.parent.parent])
                    if bool(args.key) != bool(args.preview_sha256):
                        raise ValueError("commit requires both --key and --preview-sha256")
                    phase = server.call_tool("set_workflow_phase", {"run_dir": str(run), "layer": "mesh"})
                    if phase["status"] != "ok":
                        raise ValueError(phase)
                    result = server.call_tool(
                        "cfd_transaction",
                        {
                            "run_dir": str(run),
                            "patch": {"build_mesh": True},
                            "dry_run": not args.key,
                            "idempotency_key": args.key,
                            "preview_sha256": args.preview_sha256,
                        },
                    )
        except (ValueError, KeyError, OSError, TypeError, RunStoreError, ProjectError) as exc:
            result = {"status": "blocked", "reason": str(exc)}
        emit_json(result)
        return 0 if result["status"] in ("ok", "preview", "committed", "advisory", "compared") else 2

    if cmd in ("geometry-features", "mesh-feedback"):
        from omp_platform.geometry.features import inspect_fluid
        from omp_platform.meshing.feedback import wall_feedback
        try:
            if cmd == "geometry-features":
                executable = load_config(args.config_path).freecad_exe or shutil.which("freecadcmd")
                selectors = json.loads(args.selectors.read_bytes()) if args.selectors else {}
                result = inspect_fluid(args.step, executable, selectors)
            else:
                heights = json.loads(args.heights.read_bytes()) if args.heights else {}
                result = wall_feedback(
                    RunStore(args.run_dir),
                    target=args.target_p95,
                    heights=heights,
                    remaining_attempts=args.remaining_attempts,
                    max_cells=args.max_cells,
                )
        except (ValueError, KeyError, OSError, TypeError, RunStoreError) as exc:
            result = {"status": "blocked", "reason": str(exc)}
        emit_json(result)
        return 0 if result["status"] in {"matched", "advisory", "not_applicable"} else 2

    if cmd == "mesh-check":
        from pyfluent_mcp_compat.universal import native_mesh_check
        res = native_mesh_check(args.mesh_path, dimension=args.dimension, profile=args.profile, processor_count=args.cores)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("status") == "ok" and res.get("overall_verdict") == MECHANICAL_MAX_VERDICT.value else 1

    if cmd == "reopen-check":
        if args.vof_readback is not None:
            try:
                from pyfluent_mcp_compat.vof_reopen import vof_reopen_check
                res = vof_reopen_check(args.vof_readback, args.cas_path, args.dat_path,
                                       dimension=args.dimension, processor_count=args.cores)
            except (ValueError, OSError, KeyError, TypeError, IndexError, ImportError, RunStoreError, ProjectError) as exc:
                res = dict(status="blocked", reason=str(exc), qualified=False, live_solve=False)
            emit_json(res)
            return 0 if res["status"] == "ok" else 2
        from pyfluent_mcp_compat.universal import cold_reopen_check
        res = cold_reopen_check(
            args.cas_path, args.dat_path, iterations=args.iterations, dimension=args.dimension, processor_count=args.cores
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("status") == "ok" else 1

    if cmd == "ingest-run":
        from omp_platform.store.projections import ingest_external_run
        res = ingest_external_run(
            args.run_dir,
            cas_path=args.cas_path,
            dat_path=args.dat_path,
            trn_path=args.trn_path,
            decision=args.decision,
            producer=args.producer,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    return None
