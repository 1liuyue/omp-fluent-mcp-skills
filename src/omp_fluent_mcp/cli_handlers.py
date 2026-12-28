"""Extracted CLI subcommand dispatchers for study, meshing, and universal audit commands."""
from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
import shutil
import sys
from typing import Any, Callable

from omp_platform.project import CleanupError, ProjectError, init_project_run
from omp_platform.security import OobAuthError
from omp_platform.store import RunStore, RunStoreError
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict
from pyfluent_mcp_compat.server import OmpMcpServer

from .config import load_config


def dispatch_extended_command(args: Any, emit_json: Callable[..., None]) -> int | None:
    """Handle study, regional-study, meshing, geometry, and universal CLI subcommands.

    Returns an integer exit code if handled, or None to fall through to core cli.py handlers.
    """
    cmd = args.command

    if cmd == "workflow":
        try:
            if args.action == "progress":
                from .network_progress import progress
                if (args.prune_obsolete_segments or args.require_numerical or args.require_experiment or
                        any(x is not None for x in (args.plan_sha256, args.output, args.run_id, args.disk_reference,
                                                    args.manifest_sha256, args.ledger, args.ledger_sha256, args.release))):
                    raise ValueError("unexpected_progress_arguments")
                result = progress(args)
                emit_json(dict(result, advisory_only=True, physical_verdict=Verdict.UNKNOWN.value))
                return 0 if result.get("status") == "ok" else 2
            if args.action not in ("replay","verify") and (args.require_numerical or args.require_experiment):
                raise ValueError("cannot_score_a_plan")
            if args.action in ("schedule","advance"):
                from .network_queue import schedule
                result = schedule(args)
            else:
                from omp_platform.studies.workflow_bundle import workflow
                if args.run_id is not None or args.disk_reference is not None or args.prune_obsolete_segments:
                    raise ValueError("unexpected_schedule_arguments")
                result = workflow(**{k:v for k,v in vars(args).items()
                                     if k not in ("command","require_numerical","require_experiment",
                                                  "run_id","disk_reference","prune_obsolete_segments")})
        except (ValueError, TypeError, KeyError, IndexError, ArithmeticError, OSError, ImportError,
                RunStoreError, ProjectError, CleanupError) as exc:
            # Neither the source task nor a rejected observation belongs in a CLI error.
            reason = str(exc) if type(exc) is ValueError and str(exc).isidentifier() else type(exc).__name__
            result = dict(status="blocked", reason=reason, physical_verdict=Verdict.UNKNOWN.value)
            if args.action == "progress":
                result["advisory_only"] = True
            emit_json(result)
            return 2
        if args.require_numerical or args.require_experiment:
            result["requirements_met"] = (
                (not args.require_numerical or result["summary"]["numerical_evidence_complete"] is True)
                and (not args.require_experiment or result["experiment"] == "within_tolerance"))
        emit_json(result)
        return 0 if result.get("requirements_met",True) else 2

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

    if cmd == "prepare-time-step":
        from omp_platform.studies.time_refinement import prepare_time_level
        try:
            result = prepare_time_level(args.parent_run, args.project_slug, extend_stride=args.extend_stride,
                                        blocks=args.blocks, tighten_residuals=args.tighten_residuals)
        except (ValueError, KeyError, TypeError, OSError, IndexError, ArithmeticError, RunStoreError, ProjectError) as exc:
            result = {"status": "blocked", "reason": str(exc)}
        emit_json(result)
        return 0 if result.get("status") == "ok" else 2

    if cmd == "time-step-study":
        from omp_platform.post.transient_flow import time_step_study
        try:
            result = time_step_study(args.runs, extend_stride=args.extend_stride, blocks=args.blocks,
                                     common_stride=args.common_stride)
        except (ValueError, KeyError, TypeError, OSError, IndexError, ArithmeticError, RunStoreError, ProjectError) as exc:
            result = {"status": "blocked", "reason": str(exc)}
        emit_json(result)
        key = "long_window_verdict" if args.require_statistics else "verdict"
        return 0 if result.get(key) == MECHANICAL_MAX_VERDICT.value else 2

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
                    if not args.plan:
                        raise ValueError("--plan required")
                    result = study_from_plan(args.project, args.plan)
                else:
                    if not args.runs:
                        raise ValueError("--runs required")
                    result = evaluate_study(args.runs)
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
            or result.get("published") is True
            or "files" in result
        )
        return 0 if ok_status else 2

    if cmd == "mesh-route" and (args.review_features is not None or args.evidence_run is not None):
        from omp_platform.geometry.mesh_route_review import review_mesh_routes
        if args.review_features is None:
            result = {"status": "blocked", "reason": "review_features_required"}
        elif args.new_run is not None or args.config_path is not None:
            result = {"status": "blocked", "reason": "offline_review_incompatible_options"}
        else:
            result = review_mesh_routes(args.run_dir, args.review_features, evidence_run=args.evidence_run,
                                        refinements=args.refinements)
        emit_json(dict(result, mesh_qualified=False, physical_verdict=Verdict.UNKNOWN.value))
        return 0 if result["status"] == "advisory" else 2

    if cmd in ("mesh-build", "mesh-route", "mesh-local-check", "mesh-derive", "mesh-compare", "mesh-estimate", "mesh-layers", "mesh-regional", "mesh-planar", "udf-source"):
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
            elif cmd == "mesh-local-check":
                from omp_platform.post.local_sizing import assess_pair
                result = assess_pair([args.baseline, args.refined], args.plan, args.plan_sha256)
            elif cmd == "mesh-route":
                from omp_platform.meshing.routing import route_step
                executable = load_config(args.config_path).freecad_exe or shutil.which("freecadcmd")
                result = route_step(args.run_dir, executable, refinements=args.refinements, new_run=args.new_run)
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
                from omp_platform.tx.spec_compiler import _unique_fields
                executable = load_config(args.config_path).freecad_exe or shutil.which("freecadcmd")
                selectors = json.loads(args.selectors.read_bytes(), object_pairs_hook=_unique_fields) if args.selectors else {}
                result = inspect_fluid(args.step, executable, selectors, cavity=args.sealed_cavity,
                                       passage=args.through_passage, draft_project=args.draft_project,
                                       cavity_point_m=args.cavity_point_m)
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
        from omp_platform.jobs.supervision import workstation_slot
        from pyfluent_mcp_compat.universal import native_mesh_check
        # Some PyFluent releases print startup text. Reserve stdout for the JSON receipt.
        try:
            with workstation_slot(max_slots=1, reserve_cores=args.cores), redirect_stdout(io.StringIO()):
                res = native_mesh_check(args.mesh_path, dimension=args.dimension, profile=args.profile,
                                        processor_count=args.cores, inventory=getattr(args, "inventory", False))
        except RunStoreError:
            res = dict(status="blocked", reason="workstation_busy", overall_verdict=Verdict.UNKNOWN.value)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("status") == "ok" and res.get("overall_verdict") == MECHANICAL_MAX_VERDICT.value else 1

    if cmd == "reopen-check":
        from pyfluent_mcp_compat.universal import cold_reopen_check
        res = cold_reopen_check(
            args.cas_path, args.dat_path, iterations=args.iterations, dimension=args.dimension, processor_count=args.cores,
            inventory_only=args.inventory_only,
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
