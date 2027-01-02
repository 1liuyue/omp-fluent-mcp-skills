"""Extracted CLI subcommand dispatchers for study, meshing, and universal audit commands."""
from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
import shutil
from typing import Any, Callable

from omp_platform.post.outcomes import project_result, wire_result
from omp_platform.project import CleanupError, ProjectError, init_project_run
from omp_platform.store import RunStore, RunStoreError
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict
from pyfluent_mcp_compat.server import OmpMcpServer

from .config import load_config


def dispatch_extended_command(args: Any, emit_json: Callable[..., None]) -> int | None:
    """Handle study, regional-study, meshing, geometry, and universal CLI subcommands.

    Returns an integer exit code if handled, or None to fall through to core cli.py handlers.
    """
    cmd = args.command

    def finish(contract, result, *, failure=2, **options):
        projected = project_result(contract, result, **options)
        emit_json(projected)
        return 0 if projected['command_outcome']['met'] else failure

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
        except (ValueError, KeyError, TypeError, OSError, RunStoreError, ProjectError, ImportError) as exc:
            result = {"status": "blocked", "reason": str(exc)}
        if args.action in ('run', 'report'):
            return finish("study " + args.action, result)
        emit_json(result)
        return 0 if result["status"] == "ok" else 2

    if cmd in ("regional-study", "validate-study", "research-report"):
        from omp_platform.post.research_report import build_research_report, verify_artifact_bundle
        from omp_platform.post.study_validation import validate_registered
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
                    result = evaluate_study(args.runs, project_dir=args.project)
            elif cmd == "validate-study":
                result = validate_registered(args.project, args.document, sha256=args.sha256,
                                             gci_limit_pct=args.gci_limit_pct)
            elif args.verify:
                result = verify_artifact_bundle(args.out, args.format or ())
            else:
                if not args.run or not args.spec or not args.out:
                    raise ValueError("Provide RUN --spec and --out, or --verify --out")
                result = build_research_report(args.run, args.spec, args.out, fmt=args.format)
        except (ValueError, KeyError, TypeError, OSError, ImportError, RunStoreError) as exc:
            result = {"status": "blocked", "reason": str(exc)}
        contract = cmd
        if cmd == "regional-study":
            contract += " " + args.action
        elif cmd == "research-report" and args.verify:
            contract += " --verify"
        return finish(contract, result)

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

    if cmd in ("mesh-build", "mesh-route", "mesh-derive", "mesh-compare", "mesh-estimate", "mesh-layers", "mesh-regional", "mesh-planar"):
        from omp_platform.meshing.feedback import design_boundary_layer
        from omp_platform.meshing.refinement import compare_trials, resource_envelope
        try:
            if cmd == "mesh-route":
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
                    from omp_platform.tx import SagaError
                    from omp_platform.tx.binding import BindingError
                    from pyfluent_mcp_compat.handlers_solve import preview_transaction
                    if bool(args.key) != bool(args.preview_sha256):
                        raise ValueError('commit requires both --key and --preview-sha256')
                    if args.task_scope not in (None, 'mesh', 'full'):
                        raise ValueError('operation_outside_task')
                    if args.prepare_cad:
                        if args.key:
                            raise ValueError('cad_preparation_is_not_a_commit')
                        from .cli_ops import prepare_task_cad
                        return finish('mesh-build prepare-cad', prepare_task_cad(args.run_dir))
                    server = OmpMcpServer(backend_mode='pyfluent', allowed_roots=[run.parent.parent])
                    store = RunStore(run)
                    try:
                        preview = preview_transaction(server, store, 'mesh', {'build_mesh': True})
                    except (BindingError, SagaError) as error:
                        preview = dict(status='blocked', error_code=error.code, reason=str(error),
                                       **getattr(error, 'details', {}))
                    if not args.key or preview['status'] != 'preview':
                        return finish('mesh-build preview', preview, store=store, scope='preview')
                    if preview['preview_sha256'] != args.preview_sha256:
                        raise ValueError('stale_preview')
                    from .cli_ops import admit_task
                    admit_task(args.run_dir, operation=args.task_scope or 'mesh')
                    phase = server.call_tool('set_workflow_phase', {'run_dir': str(run), 'layer': 'mesh'})
                    if phase['status'] != 'ok':
                        raise ValueError(phase)
                    result = server.call_tool(
                        "cfd_transaction",
                        {
                            "run_dir": str(run),
                            "patch": {"build_mesh": True},
                            "dry_run": False,
                            "idempotency_key": args.key,
                            "preview_sha256": args.preview_sha256,
                        },
                    )
        except (ValueError, KeyError, OSError, TypeError, RunStoreError, ProjectError) as exc:
            result = {"status": "blocked", "reason": str(exc)}
        if cmd == 'mesh-build' and args.prepare_cad:
            return finish('mesh-build prepare-cad', result)
        if cmd == 'mesh-build':
            if result['status'] == 'committed':
                from omp_platform.post.assessment import assess_run
                return finish(cmd, result, assessment=assess_run(RunStore(run), scope='mesh', depth='full'))
            return finish(cmd if args.key else 'mesh-build preview', result)
        emit_json(result)
        return 0 if result["status"] in ("ok", "preview", "committed", "advisory", "compared") else 2

    if cmd in ("domain-mesh-handoff", "domain-mesh-qualify"):
        try:
            if cmd == "domain-mesh-handoff":
                from omp_platform.meshing.domain_handoff import handoff
                result = handoff(args.project, args.verify, args.run_id, load_config(args.config_path).gmsh_python)
            else:
                from pyfluent_mcp_compat.handlers_mesh import qualify_domain
                from .cli_ops import task_store
                result = qualify_domain(task_store(args.run_dir), verify_only=args.verify_only)
        except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, ArithmeticError,
                RuntimeError, ImportError, ProjectError, RunStoreError) as exc:
            result = dict(status="blocked", reason=str(exc), mesh_qualified=False, solver_ready=False,
                          physical_verdict=Verdict.UNKNOWN.value)
        emit_json(result)
        return 0 if result["status"] == "ok" else 2

    if cmd in ("domain-draft", "domain-mesh-precheck"):
        try:
            cfg = load_config(args.config_path)
            if cmd == "domain-draft":
                from omp_platform.geometry.domain_draft import draft
                result = draft(args.project, args.step, args.selection, cfg.freecad_exe or shutil.which("freecadcmd"))
            else:
                from omp_platform.meshing.domain_precheck import precheck
                result = precheck(args.project, args.geometry, args.recipe, args.verify, cfg.gmsh_python)
        except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, ArithmeticError,
                RuntimeError, ImportError) as exc:
            emit_json(dict(status="blocked", reason=str(exc), mesh_qualified=False, solver_ready=False))
            return 2
        emit_json(result)
        return 0 if result["status"] in ("draft_created", "precheck_passed") else 2

    if cmd in ("geometry-features", "mesh-feedback"):
        from omp_platform.geometry.features import inspect_fluid
        if cmd == "geometry-features" and (args.domain_candidates or args.candidate_point_m is not None):
            from omp_platform.geometry._domain_candidates import FLAGS
            from omp_platform.geometry.features import inspect_candidates
            from omp_platform.tx.spec_compiler import _unique_fields
            try:
                if (not args.domain_candidates or args.draft_project or args.sealed_cavity
                        or args.through_passage or args.cavity_point_m is not None):
                    raise ValueError("conflicting_candidate_options")
                executable = load_config(args.config_path).freecad_exe or shutil.which("freecadcmd")
                rules = {}
                if args.selectors:
                    rules = json.loads(args.selectors.read_bytes(), object_pairs_hook=_unique_fields)
                    if not rules:
                        raise ValueError("empty_port_constraints")
                result = inspect_candidates(args.step, executable, rules, args.candidate_point_m)
            except (OSError, ValueError, RecursionError) as exc:
                result = dict(FLAGS, status="blocked", reason=str(exc))
            emit_json(result)
            return 0 if result["status"] == "advisory" else 2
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

    if cmd in ("mesh-check", "reopen-check"):
        from omp_platform.jobs.supervision import run_native_check
        from omp_platform.security import resolve_confined_path
        from pyfluent_mcp_compat.universal import cold_reopen_check, native_mesh_check
        from .cli_ops import task_store

        def invoke(remaining):
            timeout = max(1, min(240, int(remaining))) if remaining is not None else 240
            common = dict(dimension=args.dimension, processor_count=args.cores, start_timeout=timeout)
            # Some PyFluent releases print startup text. Reserve stdout for the JSON receipt.
            with redirect_stdout(io.StringIO()):
                if cmd == "mesh-check":
                    return native_mesh_check(args.mesh_path, profile=args.profile,
                                             inventory=getattr(args, "inventory", False), **common)
                return cold_reopen_check(args.cas_path, args.dat_path, iterations=args.iterations,
                                         inventory_only=args.inventory_only, **common)

        try:
            store = task_store(args.run_dir) if getattr(args, "run_dir", None) else None
            if store:
                for path in ([args.mesh_path] if cmd == "mesh-check" else [args.cas_path, args.dat_path]):
                    resolve_confined_path(path.absolute(), [store.run_dir, store.run_dir.parent.parent / "inputs"],
                                          must_exist=True)
            res = run_native_check(cmd, args.cores, invoke, store=store)
        except (ProjectError, OSError, ValueError, RunStoreError) as exc:
            res = dict(status="blocked", reason=getattr(exc, "code", type(exc).__name__),
                       overall_verdict=Verdict.UNKNOWN.value)
        # Native checks own the stdout stream, including when dispatched with a plain text printer.
        receipt = project_result(cmd, res)
        print(json.dumps(wire_result(receipt), indent=2, allow_nan=False))
        return 0 if receipt["command_outcome"]["met"] else 1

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
        return finish(cmd, res, failure=1, store=RunStore(args.run_dir) if res.get('ok') else None, scope='external')

    return None
