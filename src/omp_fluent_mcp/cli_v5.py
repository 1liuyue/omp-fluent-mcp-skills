"""JSON entry points for v5. Imports of optional engines stay local to their commands."""
from contextlib import closing
from dataclasses import asdict
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

from omp_platform.security import resolve_confined_path
from omp_platform.store import RunStore, RunStoreError, sha256_file
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict


def add_hook_options(parser):
    parser.add_argument("--input", type=Path)
    parser.add_argument("--check-host", action="store_true")


def hook_check(args, emit):
    from omp_platform.guardrails import evaluate_pre_tool_use

    try:
        path = args.input
        if path is not None:
            path = resolve_confined_path(path.absolute(), [path.absolute().anchor], must_exist=True)
        event = _parse_object(path.read_text(encoding="utf-8-sig") if path else sys.stdin.read())
        state = {}
        if args.check_host:
            import psutil
            state["available_ram_gb"] = psutil.virtual_memory().available / 1024**3
        decision = evaluate_pre_tool_use(event, system_state=state)
    except (ValueError, OSError, ImportError, RecursionError):
        emit(dict(status="error", error_code="invalid_hook_input"))
        return 1
    emit(asdict(decision))
    if not decision.allowed:
        print(decision.rule_id, decision.message, decision.remediation, file=sys.stderr)
    return decision.exit_code


def _input_object(path):
    if path is None:
        return _parse_object(sys.stdin.read())
    path = path.absolute()
    return _read(resolve_confined_path(path, [path.anchor], must_exist=True))


def audit_field(args, emit):
    from pyfluent_mcp_compat.arguments import validate_arguments
    from pyfluent_mcp_compat.handlers_post import physicality

    try:
        point = _input_object(args.input)
        if point.setdefault("mode", "physicality") != "physicality":
            raise ValueError("invalid_mode")
        result = validate_arguments("validation_audit", point) or physicality(point)
    except (ValueError, OSError, RecursionError):
        result = dict(status="error", error_code="invalid_arguments")
    emit(result)
    return 0 if result.get("verdict") == MECHANICAL_MAX_VERDICT.value else 1


def sanity_check(args, emit):
    from pyfluent_mcp_compat.arguments import validate_arguments
    from pyfluent_mcp_compat.handlers_frame import physics_check

    try:
        point = _input_object(args.input)
        result = validate_arguments("physics_check", point) or physics_check(point)
    except (ValueError, OSError, RecursionError):
        result = dict(status="error", error_code="invalid_arguments")
    emit(result)
    return 0 if result["status"] == "ok" else 1


def _read(path):
    return _parse_object(path.read_text(encoding="utf-8-sig"))


def _parse_object(text):
    def unique(items):
        obj = dict(items)
        if len(obj) != len(items):
            raise ValueError("duplicate_key")
        return obj

    raw = json.loads(text.lstrip("\ufeff"), object_pairs_hook=unique)
    json.dumps(raw, allow_nan=False)
    if not isinstance(raw, dict):
        raise ValueError("expected_object")
    return raw


def _compose(args):
    from pyfluent_mcp_compat.server import OmpMcpServer

    run = args.run_dir.resolve(strict=True)
    store = RunStore(run)
    if not store.db_path.is_file():
        raise ValueError("run_not_found")
    patch = _read(args.patch)
    server = OmpMcpServer(backend_mode="fake", allowed_roots=[run.parent.parent if run.parent.name == "runs" else run])
    for layer in ("mesh", "frame"):
        phase = server.call_tool("set_workflow_phase", dict(run_dir=str(run), layer=layer))
        if phase.get("status") != "ok":
            return phase, False
    result = server.call_tool("spec_compose", dict(run_dir=str(run), patch=patch, compile=args.freeze))
    if result.get("status") != "ok" or not args.freeze:
        return result, result.get("status") == "ok"
    if not result.get("ready_to_compile"):
        return result, False
    from omp_platform.project.manager import verify_inputs_integrity
    from omp_platform.store._coordination import execution_fence
    from omp_platform.store._publish_files import publication_lock
    from omp_platform.tx import freeze_spec_snapshot

    if run.parent.name != "runs":
        raise ValueError("project_run_required")
    project = run.parent.parent
    with publication_lock(store), execution_fence():
        if denied := server._require_authorized_write(store, tool_name="spec_compose"):
            return denied, False
        store.require_task_not_stopped(store.verify_spec_snapshot_integrity())
        source = resolve_confined_path("project.json", [project], must_exist=True)
        manifest = resolve_confined_path("inputs/input_manifest.json", [project], must_exist=True)
        path = resolve_confined_path("setup/spec-draft.json", [run], must_exist=True)
        if sha256_file(path) != result["artifact"]["sha256"]:
            raise ValueError("draft_integrity_error")
        draft = dict(result["draft"])
        draft.pop("discovered_zones", None)
        draft.pop("connectivity", None)
        if _read(source) != draft:
            raise ValueError("project_draft_mismatch")
        digest = sha256_file(manifest)
        if verify_inputs_integrity(project)["verdict"] != MECHANICAL_MAX_VERDICT:
            raise ValueError("input_drift")
        snapshot = freeze_spec_snapshot(source, run, input_manifest_sha256=digest)
    result["snapshot_file_sha256"] = snapshot["snapshot_file_sha256"]
    return result, True


def _udf(args):
    from omp_platform.udf import UdfAbiProfile, audit_source, preprocess_source, promote_udf
    from omp_platform.udf.ast_sandbox import read_regular

    if args.command == "promote-udf":
        platform = args.platform or ("windows" if os.name == "nt" else "linux")
        att = promote_udf(args.project_dir, args.source_path.absolute(),
                          expected_hooks=[tuple(h.split(":")) for h in args.hook],
                          profile=UdfAbiProfile.fluent_242(platform))
        return dict(asdict(att), binary_path=str(att.binary_path), status="promoted"), True
    audit = audit_source(args.source_path)
    result = dict(asdict(audit), verdict=audit.verdict)
    if audit.violations:
        return result, False
    if args.preprocess:
        unit = preprocess_source(read_regular(args.source_path).decode(), entries=audit.entries)
        if unit.source_sha256 != audit.source_sha256 or unit.entries != audit.entries:
            raise ValueError("source_drift")
        result.update(expanded_sha256=unit.expanded_sha256,
                      preprocessor_config_sha256=unit.preprocessor_config_sha256)
    return result, True


def _post(args):
    from omp_platform.post import PostOp, cross_check_observations

    path = args.h5_path
    if not path.name.endswith((".cas.h5", ".dat.h5")):
        raise ValueError("expected_cff_pair")
    base = path.name[:-7]
    doc = _read(args.ops)
    spec = doc.get("spec", doc) if "observations" in doc else {}
    observations = doc.get("observations", doc)
    case, data = (resolve_confined_path(base + suffix, [path.parent], must_exist=True)
                  for suffix in (".cas.h5", ".dat.h5"))
    result = PostOp(case, data, spec=spec).execute(
        observations, series=doc.get("series"))
    output = dict(observations=result)
    if args.online:
        online = _read(args.online)
        check = cross_check_observations(result, online.get("observations", online))
        output.update(cross_check=check)
        return output, check["overall_verdict"] == MECHANICAL_MAX_VERDICT
    return output, True


def _render(args):
    from omp_platform.viz import execute
    from omp_platform.viz.offline import prepare

    doc = _read(args.vizspec)
    if not args.check and args.out is None:
        raise ValueError("VIZ_OUTPUT_REQUIRED")
    if not args.check and any((p/".evidence/state.db").exists() for p in (args.out, *args.out.parents)):
        raise ValueError("protected_output")
    if "batch" in doc:
        from omp_platform.viz.series import batch
        return batch(doc, args.vizspec.parent, args.out, check=args.check, backend=args.backend)
    plan, inputs, style = prepare(doc, args.vizspec.parent, backend=args.backend)
    if args.check:
        detail = {}
        if hasattr(inputs, "analysis"):
            detail = dict(analysis=inputs.analysis["stats"], product_pages=inputs.product_pages,
                          analysis_resources=inputs.analysis["resources"],
                          input_cells=sum(len(f.data.values) for f in plan.fields))
        return dict(status="checked", sources=inputs.records, image_rendered=False, **detail,
                    scales=[s.model_dump() for s in plan.scales], backend=args.backend,
                    delivery_eligible=False, plan_sha256=plan.plan_sha256), True
    args.out.mkdir(parents=True, exist_ok=True)
    result = execute(plan, args.out, backend=args.backend, publication=style, inputs=inputs, document=doc)
    return result, result["verdict"] == MECHANICAL_MAX_VERDICT


def _publish_mesh(draft, path):
    """Create path exclusively. Only Windows rename refuses existing targets."""
    if os.name == "nt":
        os.rename(draft, path)
        return

    import errno

    try:
        os.link(draft, path)
        return
    except OSError as exc:
        if sys.platform != "linux" or exc.errno not in (errno.ENOSYS, errno.EOPNOTSUPP, errno.ENOTSUP):
            raise
        import ctypes

        rename = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
        if rename is None:
            raise

    # Linux only. Never fall back to ordinary POSIX rename.
    at_fdcwd, rename_noreplace = -100, 1
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(at_fdcwd, os.fsencode(draft), at_fdcwd, os.fsencode(path), rename_noreplace) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def _mesh(args):
    from tempfile import TemporaryDirectory

    from omp_platform.ir import MeshIntentSpec, SourceSpec
    from omp_platform.meshing import Loop, Shell, compile_mesh_intent, generate_mesh, mesh_digest

    text = args.spec_json.read_text(encoding="utf-8-sig")
    doc = _parse_object(text)
    intent = MeshIntentSpec.model_validate(doc["mesh_intent"])
    source = SourceSpec.model_validate(doc["source"])
    plan = compile_mesh_intent(intent, source, discovered_zones=doc.get("discovered_zones"))
    sizing = intent.sizing
    if (plan.backend != "gmsh" or not sizing or intent.recipe or intent.boundary_layers
            or intent.capping or intent.native_meshing_ops or sizing.curvature_angle_deg
            or intent.domain_extraction not in ("direct_fluid", "multi_region_assembly")):
        raise ValueError("unsupported_general_mesh_controls")
    # Existing no-field STEP handoffs carry declarative region roles. Do not
    # combine new sizing fields with unsupported region operations.
    gap = sizing.cells_per_gap
    if gap is not None and (
        sizing.local or plan.dimension != 2 or source.two_dim_space != "planar"
        or intent.domain_extraction != "direct_fluid" or not doc.get("geometry", doc).get("loops")
    ):
        raise ValueError("unsupported_general_mesh_controls")
    if (sizing.local or gap is not None) and (
        intent.region_rules or not intent.discard_dead_zones
        or set(doc.get("discovered_zones") or {}) != set(plan.zones)
    ):
        raise ValueError("unsupported_general_mesh_controls")
    if gap is not None and [op["value"] for op in plan.operations if op["op"] == "cells_per_gap"] != [gap]:
        raise ValueError("mesh_gap_sizing_drift")
    planned = [op for op in plan.operations if op["op"] == "local_sizing"]
    requested = [dict(op="local_sizing", **item.model_dump()) for item in sizing.local]
    if mesh_digest(planned) != mesh_digest(requested):
        raise ValueError("mesh_local_sizing_drift")
    scale = plan.protected["scale_to_m"]

    def points(rows):
        return tuple(tuple(x*scale for x in row) for row in rows)

    geometry = doc.get("geometry", doc)
    if gap is not None:
        from omp_platform.meshing.planar_gaps import MAX_EDGES

        rings = geometry["loops"]
        if len(rings) > MAX_EDGES or sum(len(item["points"])-1 for item in rings) > MAX_EDGES:
            raise ValueError("MESH_GAP_BUDGET")
        if any(len(point) != 2 for item in rings for point in item["points"]):
            raise ValueError("MESH_INVALID_LOOP")
    loops = [Loop(item["zone"], points(item["points"]), tuple(item["edges"])) for item in geometry.get("loops", [])]
    shells = [Shell(item["zone"], tuple((name, points(face)) for name, face in item["faces"]))
              for item in geometry.get("shells", [])]
    step = None
    region = "domain"
    if not loops and not shells:
        from omp_platform.geometry import audit_step_file
        step = resolve_confined_path(source.rel_path, [args.spec_json.parent], must_exist=True)
        audit = audit_step_file(step)
        if (audit["sha256"] != source.sha256 or
                audit["length_unit"] != ("inch" if source.coord_unit == "in" else source.coord_unit)):
            raise ValueError("mesh_source_drift")
        regions = doc.get("topology", {}).get("regions", {})
        if regions:
            single, = regions.values()
            region = single["zone"]
    options = dict(dimension=plan.dimension, size_m=sizing.max_size_m, min_size_m=sizing.min_size_m,
                   loops=loops, shells=shells, step_path=step, region=region, local=sizing.local)
    try:
        if gap is not None:
            from omp_platform.meshing.gmsh_general import _generate_mesh

            mesh = _generate_mesh(**options, cells_per_gap=gap, request_text=text)
        else:
            mesh = generate_mesh(**options)
    except (ValueError, ImportError) as exc:
        if hasattr(exc, "gap_diagnostics"):
            exc.plan_digest = plan.plan_digest
            exc.request_digest = mesh_digest(doc)
        raise
    except Exception as exc:  # Gmsh raises the base Exception for native errors.
        raise ValueError("gmsh_failed") from exc
    if step and sha256_file(step) != source.sha256:
        raise ValueError("mesh_source_drift")
    output = dict(plan_digest=plan.plan_digest, dimension=mesh.dimension, units=plan.units,
                  measures=mesh.measures, cells=sum(map(len, mesh.cells.values())), nodes=len(mesh.nodes))
    if gap is not None:
        output.update(gap_diagnostics=mesh.gap_diagnostics, request_digest=mesh_digest(doc),
                      mesh_qualified=False, physical_verdict=Verdict.UNKNOWN)
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        path = args.out / "mesh.json"
        if resolve_confined_path(path, [args.out]) != path:
            raise ValueError("protected_output")
        payload = dict(output, nodes={str(k): list(v) for k, v in mesh.nodes.items()}, cells=mesh.cells,
                       boundaries=mesh.boundaries,
                       interfaces=[dict(zones=k, faces=v) for k, v in mesh.interfaces.items()])
        # Publish a complete file exclusively, even if serialization or hashing fails.
        tmp = TemporaryDirectory(dir=args.out)
        try:
            draft = Path(tmp.name) / "mesh.json"
            if gap is not None:
                expected_digest = mesh_digest(payload)
            with draft.open("x", encoding="utf-8") as stream:
                json.dump(payload, stream, allow_nan=False)
            output.update(mesh_path=str(path), sha256=sha256_file(draft))
            if gap is not None and mesh_digest(json.loads(draft.read_bytes())) != expected_digest:
                raise ValueError("mesh_readback_drift")
            _publish_mesh(draft, path)
        finally:
            try:
                tmp.cleanup()
            except Exception as exc:
                # Exclusive publication is the commit point. Preserve the
                # original failure or report a separate cleanup warning.
                output["cleanup_warning"] = type(exc).__name__
    return output, True


def _study(args):
    from omp_platform.studies import StudyDAG, StudyNode, summarize_study_dag

    doc = _read(args.dag_json)
    rows = doc.pop("results", [])
    dag = StudyDAG(nodes=[StudyNode(**n) for n in doc.pop("nodes")], **doc)
    plan = dag.preflight()
    output = dict(study_id=dag.study_id, order=list(plan),
                  warmstart={name: item["warmstart_audit"] for name, item in plan.items()})
    if args.store:
        path = args.store.resolve()
        if len(path.parents) < 4:
            raise ValueError("expected_study_ledger")
        project = path.parents[3]
        if path != project / "studies" / dag.study_id / ".evidence/state.db":
            raise ValueError("expected_study_ledger")
        if args.action == "plan" and not path.exists():
            dag.materialize(project)
        rows = dag.read_nodes(project)
    if args.action == "evaluate":
        output.update(summarize_study_dag(dag, rows))
    return output, output.get("verdict") in (None, MECHANICAL_MAX_VERDICT)


def _run(args):
    if args.command == "diff":
        from omp_platform.post import compare_runs
        result = compare_runs(args.run_a, args.run_b, verify_hashes=args.verify_hashes)
        return result, result["comparability"]["comparable"]
    if args.command == "discover":
        from omp_platform.discover import discover_case_input
        return discover_case_input(args.input_path).model_dump(mode="json"), True
    if args.command == "micro-qualify":
        from pyfluent_mcp_compat.fluent242.micro_live import micro_qualify
        if args.cache.is_file() and args.cache.stat().st_size:
            with closing(sqlite3.connect(args.cache.as_uri()+"?mode=ro", uri=True)) as db:
                if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='qualification_cache'").fetchone():
                    raise ValueError("expected_qualification_cache")
        return micro_qualify(_read(args.spec_json), args.cache, live=args.live)
    return {"compose": _compose, "udf-check": _udf, "promote-udf": _udf, "post": _post,
            "render": _render, "mesh": _mesh, "study-dag": _study}[args.command](args)


def dispatch(args, emit):
    try:
        for name, path in vars(args).items():
            if isinstance(path, Path):
                absolute = path.absolute()
                resolved = resolve_confined_path(absolute, [absolute.anchor])
                if name in {"cache", "run_dir", "out", "store", "project_dir"} and any(
                        part.rstrip(" .").casefold() in ("inputs", "input") for part in resolved.parts):
                    raise ValueError("protected_output")
                if name in {"cache", "out"} and any(
                        part.rstrip(" .").casefold() == ".evidence" for part in resolved.parts):
                    raise ValueError("protected_output")
                setattr(args, name, resolved)
        result, ok = _run(args)
        emit(result)
        return 0 if ok else 1
    except (ValueError, OSError, RuntimeError, RunStoreError, sqlite3.Error, LookupError,
            TypeError, AttributeError, ArithmeticError, ImportError) as exc:
        # Native launch exceptions can include credentials. Keep only structured error codes.
        code = getattr(exc, "code", None)
        if not code and isinstance(exc, ValueError) and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{1,80}", str(exc)):
            code = str(exc)
        if not code and args.command == "render" and isinstance(exc, ValueError):
            prefix = re.match(r"^(VIZ_[A-Z_0-9]{1,72})(?:[ :]|$)", str(exc))
            code = prefix.group(1) if prefix else None
        error = dict(status="error", command=args.command, verdict=Verdict.UNKNOWN,
                     error_code=code or type(exc).__name__)
        if args.command == "mesh" and isinstance(exc, OSError) and exc.errno is not None:
            error["errno"] = exc.errno
        if hasattr(exc, "gap_diagnostics"):
            error.update(gap_diagnostics=exc.gap_diagnostics, mesh_qualified=False, physical_verdict=Verdict.UNKNOWN,
                         plan_digest=exc.plan_digest, request_digest=exc.request_digest)
        emit(error)
        return 1
