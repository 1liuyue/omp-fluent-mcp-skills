"""Extracted L0 (env) and L1 (frame) tool handlers for OmpMcpServer."""
from __future__ import annotations

from contextlib import ExitStack
from hashlib import sha256
from inspect import signature
import json
import re
import sys
from typing import TYPE_CHECKING, Any

from omp_platform.jobs.supervision import (
    check_budget, slot_requirements, verify_launch_inputs, workstation_slot,
)
from omp_platform.memory.context import open_memory, read_history
from omp_platform.memory.history import summary_receipt
from omp_platform.memory.orchestrator import STAGES, recommend
from omp_platform.physics import evaluate_physics_sanity, operating_scales
from omp_platform.project import ArtifactView, compute_required_actions
from omp_platform.project.manager import init_run_at_path, verify_live_project
from omp_platform.security import PathSecurityError, atomic_write_json, resolve_confined_path
from omp_platform.spec_identity import canonical_digest
from omp_platform.store import RunStore, grant_allows, sha256_file
from omp_platform.store._coordination import execution_fence
from omp_platform.store._publish_files import destination, publication_lock
from omp_platform.store._external import external_scope
from omp_platform.tx.permissions import required_solve_actions

from .catalog import TOOL_CATALOG
from .layers import validate_layer_name
from .fluent242.api_tree import load_api_tree_v2
from .profile import DEFAULT_PROFILE, PROFILES_ROOT, capability_matrix, profile_status

if TYPE_CHECKING:
    from .server import OmpMcpServer

FRAME_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "env_probe",
        "memory_query",
        "create_run",
        "run_status",
        "case_inspect",
        "case_discover",
        "spec_compose",
        "api_discover",
        "physics_check",
        "set_workflow_phase",
        "connect",
        "disconnect",
    }
)


_SCALE_FIELDS = signature(operating_scales).parameters


def physics_check(args):
    """Shared by the tool and CLI after validating the flat input contract."""
    try:
        scales = operating_scales(**{k: v for k, v in args.items() if k in _SCALE_FIELDS})
        sanity = evaluate_physics_sanity(scales, **{k: v for k, v in args.items() if k != "target_yplus"})
    except (ArithmeticError, ValueError):
        return dict(status="error", error_code="invalid_arguments",
                    message="Check magnitudes and SI units. Derived scales must be finite.")
    return dict(status="ok", scales=scales, **{k: v for k, v in sanity.items() if v is not None})


def _resume_discovery(server, store, saved, base, patch):
    """Only a registered draft can supply cached facts. Recheck its source bytes."""
    from omp_platform.discover import TopologyManifest, discover_case_input

    trusted = saved if saved and "discovered_zones" in saved else None
    if trusted:
        ref = trusted["source"]
    else:
        # Source references are flat. Inspect the same overlay as the graph
        # will use, including a path and digest supplied on separate calls.
        previous = (base or {}).get("source")
        if not isinstance(previous, dict):
            previous = {}
        update = patch.get("source", {})
        if not isinstance(update, dict):
            return None
        ref = {**previous, **update}
        name = str(ref.get("rel_path", "")).strip().lower()
        # Keep the existing ASCII base recovery path. A new patch by itself
        # triggers discovery for CFF mesh and case containers.
        ascii_base = name.endswith(".msh") and previous.get("rel_path")
        if not ascii_base and not name.endswith((".msh.h5", ".cas.h5")):
            return None
        # Missing required fields are reported by CaseGraph validation. Do
        # not pin an incomplete case as a standalone case before data arrives.
        if not ref.get("kind") or not ref.get("sha256"):
            return None
        if ref["kind"] == "case_data" and not (ref.get("data_rel_path") and ref.get("data_sha256")):
            return None

    def checked_path(prefix):
        rel = ref[prefix + "rel_path"]
        if not trusted:
            from omp_platform.ir.schema import FileRef
            try:
                FileRef.relative(rel)
            except ValueError as exc:
                raise PathSecurityError("Expected a confined relative input path") from exc
            if "/" in rel and not rel.startswith("inputs/"):
                raise PathSecurityError("Expected a project input reference")
            if prefix and not rel.lower().endswith(".dat.h5"):
                raise ValueError("invalid_case_data_pair")
        root = store.run_dir
        if root.parent.name == "runs":
            root = root.parent.parent
        elif server.allowed_roots:
            root = server.allowed_roots[0]
        path = server._confine(resolve_confined_path(rel, [root], must_exist=True), must_exist=True)
        if sha256_file(path) != ref.get(prefix + "sha256"):
            raise ValueError("source changed since discovery")
        return path

    source = checked_path("")
    data = checked_path("data_") if ref.get("kind") == "case_data" else None
    if trusted and ("connectivity" in trusted or ref["kind"] == "cad"):
        return TopologyManifest(
            source_kind=ref["kind"], kernel_used="verified_draft", zones=trusted["discovered_zones"],
            connectivity=trusted.get("connectivity", {}),
            **{key: ref[key] for key in ("rel_path", "sha256", "dimension", "data_rel_path", "data_sha256")
               if key in ref},
        )
    return discover_case_input(source, data_path=data)


def _source_identity(source):
    # Coordinate units can be supplied when completing the discovery draft.
    return {key: source.get(key) for key in (
        "kind", "rel_path", "sha256", "dimension", "data_rel_path", "data_sha256",
    )}


def _resume_placeholders(record, saved, base, patch, manifest):
    """Return eligible zones and any pure skeleton to carry one publication forward."""
    from omp_platform.discover.synthesizer import _replay_aliases

    digest = canonical_digest(base)
    current = digest == canonical_digest(saved)
    automatic = set(record["zones"]) if current else set()
    update = patch.get("source", {})
    if manifest is None or not isinstance(update, dict) or patch.keys() & {"connectivity", "discovered_zones"}:
        return automatic, None
    source = _source_identity(saved["source"])
    if _source_identity({**source, **update}) != source:
        return automatic, None
    if current:
        if record.get("pure_discovery") is True:
            return automatic, dict(digest=digest, source=source, zones=record["zones"])
        return automatic, None

    history = record.get("history")
    if (history and history.get("sha256") == record["sha256"] and history.get("digest") == digest
            and history.get("source") == source == _source_identity(base["source"])):
        return _replay_aliases(patch, manifest.zones, set(history["zones"])), None
    return set(), None


def _placeholder_record(artifact, automatic, pure, seed, saved, draft):
    record = dict(sha256=artifact["sha256"], zones=sorted(automatic))
    if pure and automatic:
        record["pure_discovery"] = True
    bindings = draft.get("boundaries")
    if seed and isinstance(bindings, dict):
        # Completing a role preserves one rename opportunity. Claiming
        # its bare bytes revokes it, even if the artifact SHA is unchanged.
        eligible = [
            zone for zone in seed["zones"] if zone in automatic or (
                zone in bindings and bindings[zone] != saved["boundaries"][zone])
        ]
        if eligible:
            record["history"] = dict(seed, sha256=artifact["sha256"], zones=eligible)
    return record if automatic or "history" in record else None


def _compose(server, store, args, manifest):
    from omp_platform.discover import compose_case_graph_spec

    rel = "setup/spec-draft.json"
    with publication_lock(store), execution_fence():
        if denied := server._require_authorized_write(store, tool_name="spec_compose"):
            return denied
        integrity = store.verify_spec_snapshot_integrity()
        if error := server._snapshot_error(store, integrity):
            return error
        store.require_task_not_stopped(integrity)
        path = destination(store.run_dir, rel)
        base = args.get("base_spec")
        saved = None
        prior = next((a for a in store.list_artifacts() if a["rel_path"] == rel), None)
        if prior or path.exists():
            if not prior or prior["producer"] != "spec_compose" or not path.is_file():
                return dict(status="error", error_code="draft_integrity_error")
            content = path.read_bytes()
            if sha256(content).hexdigest() != prior["sha256"]:
                return dict(status="error", error_code="draft_integrity_error")
            if manifest is None:
                saved = json.loads(content)
                if base is None:
                    base = saved
        patch = args.get("patch", {})
        if manifest is None and "declared_unit" in args:
            if not isinstance(patch.get("source", {}), dict):
                return dict(status="error", error_code="invalid_patch")
            patch = dict(patch, source={**patch.get("source", {}), "coord_unit": args["declared_unit"]})
        resume = manifest is None
        automatic = set()
        seed = None
        provenance = store.get_kv("spec_draft_placeholders")
        if resume:
            manifest = _resume_discovery(server, store, saved, base, patch)
            if saved is not None and provenance and provenance.get("sha256") == prior["sha256"]:
                automatic, seed = _resume_placeholders(provenance, saved, base, patch, manifest)
        result = compose_case_graph_spec(manifest, base_spec=base, patch=patch,
                                         compile=args.get("compile", False), resume=resume, automatic=automatic)
        atomic_write_json(path, result["draft"])
        artifact = store.register_artifact(path=path, role="spec_draft", producer="spec_compose")
        pure = not resume and base is None and not patch
        updated = _placeholder_record(artifact, automatic, pure, seed, saved, result["draft"])
        if updated != provenance:
            store.set_kv("spec_draft_placeholders", updated)
    return dict(status="ok", artifact=artifact, **result)


def _host_tree(server, fingerprint=None, lock=None):
    if not fingerprint:
        fingerprint = profile_status(server._confine(DEFAULT_PROFILE)).get("host_fingerprint")
    if not isinstance(fingerprint, str) or not re.fullmatch("[0-9a-f]{64}", fingerprint):
        return None
    if lock is None or not server._confine(lock.with_name("api_tree.v2.json")).is_file():
        lock = server._confine(PROFILES_ROOT / fingerprint / "profile-lock.json")
    if not lock.is_file():
        return None
    try:
        tree = load_api_tree_v2(server._confine(lock.with_name("api_tree.v2.json")))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return tree if tree.host_fingerprint == fingerprint and tree.nodes else None


def handle_frame_tool(
    server: OmpMcpServer,
    name: str,
    args: dict[str, Any],
    store: RunStore | None,
) -> dict[str, Any]:
    """Dispatch L0 env and L1 frame tools."""
    # --- L0: env ---
    if name == "env_probe":
        lock_arg = args.get("profile_lock_path")
        safe_lock = server._confine(lock_arg or DEFAULT_PROFILE, must_exist=False)
        config = None
        if "config_path" in args:
            from omp_fluent_mcp.config import load_config

            path = server._confine(args["config_path"])
            config = {"exists": path.is_file(), "valid": False}
            if config["exists"]:
                try:
                    settings = load_config(path)
                except (OSError, ValueError):
                    # Config diagnostics can contain private values. Never apply these settings.
                    config["error_code"] = "invalid_config"
                else:
                    config.update(valid=True, schema_version=settings.schema_version)
        prof = profile_status(safe_lock)
        fingerprint = prof.get("host_fingerprint")
        tree = _host_tree(server, fingerprint, safe_lock) if fingerprint else None
        return {
            "status": "ok",
            "session_id": server.session_id,
            "python": sys.version.split()[0],
            "backend_connected": server.backend.connected,
            "backend_name": getattr(server.backend, "backend_name", "unknown"),
            "backend_status": getattr(server.backend, "backend_status", "unknown"),
            "backend_mode": server.backend_mode,
            "tool_count": len(TOOL_CATALOG),
            "profile": prof if lock_arg or prof["exists"] else None,
            "host_fingerprint": fingerprint,
            "api_tree_v2": {"available": tree is not None, "node_count": len(tree.nodes) if tree else None},
            "config": config,
            "memory": server._recommend("env"),
        }

    if name == "memory_query":
        if "run_dir" in args and store is None:
            return {"status": "error", "error_code": "run_not_found"}
        project = server._confine(args["project_dir"], must_exist=True) if "project_dir" in args else None
        mode = args.get("mode", "l0")
        try:
            if mode == "history":
                return dict(status="ok", mode=mode, items=read_history(store, server.allowed_roots))
            context = open_memory(
                server.memory_root,
                run=store,
                project_dir=project,
                allowed_roots=server.allowed_roots,
            )
        except (OSError, ValueError, RuntimeError) as exc:
            return {"status": "error", "error_code": getattr(exc, "code", "memory_context_unavailable")}
        mem = context.cards
        if mode == "l0":
            return {"status": "ok", "mode": "l0", "items": mem.build_l0_index()}
        if mode == "l1":
            stage = str(args.get("stage") or "").strip().upper() or None
            if store and not stage and not args.get("query"):
                stage = STAGES.get(store.get_session_layer(server.session_id))
            ranking = args.get("ranking", "hybrid")
            if ranking == "hybrid" and stage in STAGES.values() and not args.get("query") and (store or project):
                return dict(recommend(context, stage, top_k=int(args.get("top_k", 5))), mode="l1")
            return {
                "status": "ok",
                "mode": "l1",
                "items": mem.recall_l1(
                    ranking=ranking,
                    stage=stage,
                    query=args.get("query"),
                    context=context.task,
                    top_k=int(args.get("top_k", 5)),
                ),
            }
        if mode == "l2":
            return {"status": "ok", "mode": "l2", "card": mem.read_l2(str(args["card_id"]))}
        if mode == "pitfalls":
            return {
                "status": "ok",
                "mode": "pitfalls",
                "items": mem.recall_pitfalls(
                    context=context.task,
                    error_text=args.get("error_text"),
                    code_snippet=args.get("code_snippet"),
                    solver_type=args.get("solver_type"),
                    turbulence=args.get("turbulence"),
                    error_code=args.get("error_code"),
                    top_k=int(args.get("top_k", 2)),
                ),
            }
        return {"status": "error", "error_code": "invalid_mode", "message": f"Unsupported mode: {mode}"}

    # --- L1: frame ---
    if name in {"case_discover", "spec_compose"}:
        from omp_platform.discover import discover_case_input

        if name == "spec_compose":
            if denied := server._require_authorized_write(store, tool_name=name):
                return denied
        manifest = None
        if "input_path" in args:
            path = server._confine(args["input_path"], must_exist=True)
            data = server._confine(args["data_path"], must_exist=True) if "data_path" in args else None
            manifest = discover_case_input(path, declared_unit=args.get("declared_unit"), data_path=data)
        if name == "case_discover":
            return dict(status="ok", **manifest.model_dump(mode="json"))
        return _compose(server, store, args, manifest)

    if name == "create_run":
        target = server._confine(args["run_dir"])
        if target.parent.name != "runs" and target.is_dir():
            # Standalone initialization is in-place, unlike staged project birth.
            reserved = ("README.md", "run.json", "manifest.json", ".evidence", "input", "setup", "solve", "result")
            if any((target / entry).exists(follow_symlinks=False) for entry in reserved):
                return dict(status="error", error_code="run_directory_conflict",
                            message="Choose a new Run directory without existing projections or stage folders.")
        result = init_run_at_path(
            target,
            decision=str(args.get("decision", "unspecified")),
            run_id=args.get("run_id"),
            from_parent=args.get("parent_run_id"),
            parent_checkpoint_sha256=args.get("parent_checkpoint_sha256"),
        )
        created = RunStore(target)
        result["memory"] = server._recommend("frame", created)
        created.append_event(
            phase="frame",
            action="memory_recommend",
            target="create_run",
            mutating=False,
            status=result["memory"]["status"],
            detail=summary_receipt(result["memory"]),
        )
        return result

    if name == "run_status":
        if store is None:
            return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
        from omp_platform.post.assessment import assess_facts
        from omp_platform.post.facts import read_assessment_facts
        with store.read_snapshot() as view:
            facts = read_assessment_facts(view)
            active = view.get_active_grant()
            layer = view.get_session_layer(server.session_id)
            task = view.task_status()
        if active:
            active.pop("challenge_nonce", None)
        return dict(status="ok", task=task, session_id=server.session_id, active_layer=layer, run_meta=facts.meta,
                    active_grant=active, solve_job=facts.job, gates=facts.gates, transactions=facts.transactions,
                    artifacts=facts.artifacts, assessment=assess_facts(facts))

    if name == "case_inspect":
        if store is None:
            return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
        verify = bool(args.get("verify_hashes", False))
        if verify and store.run_dir.parent.name == "runs":
            server._confine(store.run_dir.parent.parent, must_exist=True)
        extra = {}
        if "compare_run_dir" in args:
            from omp_platform.post import compare_runs

            other = server._confine(args["compare_run_dir"], must_exist=True)
            if verify and other.parent.name == "runs":
                server._confine(other.parent.parent, must_exist=True)
            extra["comparison"] = compare_runs(store.run_dir, other, verify_hashes=verify)
        return {"status": "ok", **ArtifactView(store.run_dir).inspect(verify_hashes=verify), **extra}

    if name == "api_discover":
        q = str(args.get("query", "")).strip().lower()
        path = args.get("path") or ""
        if path == "api_tree.v2" or path.startswith("api_tree.v2."):
            tree = _host_tree(server, path.removeprefix("api_tree.v2").lstrip("."))
            if tree is None:
                return dict(status="unavailable", reason="api_tree_required_for_tier2")
            matches = [k for k in tree.nodes if q in k.lower()]
            return dict(status="ok", source="api_tree.v2", host_fingerprint=tree.host_fingerprint,
                        service_pack=tree.service_pack, count=len(matches), nodes={k: tree.nodes[k].model_dump() for k in matches[:100]},
                        truncated=len(matches) > 100)
        if path in {"case_graph_spec", "case_graph_v4"}:
            from omp_platform.ir import CaseGraphSpec
            return dict(status="ok", source=args["path"], schema=CaseGraphSpec.model_json_schema())
        if path in {"simulation_spec", "simulation_spec.v3"}:
            return dict(status="unsupported", error_code="unsupported_schema", suggested_path="case_graph_spec")

        if path == "capabilities" or path.startswith("capabilities."):
            from omp_platform.tx.capabilities import capability_qualification_status, list_capabilities

            category = path.split(".", 1)[1] if "." in path else None
            caps = list_capabilities(category=category, query=q or None)
            matrix = capability_matrix(
                DEFAULT_PROFILE,
                include_capabilities=True,
                dimension=args.get("dimension", server._session_config.get("dimension", 3)),
                mode=args.get("mode", "solver"),
                backend_status=server.backend.backend_status,
            )
            op_states = {row["operation"]: row for row in matrix["operations"]}
            qualified_caps = capability_qualification_status(
                list_capabilities(),
                operation_states=op_states,
                dimension=matrix["dimension"], mode=matrix["mode"],
                backend_status=server.backend.backend_status,
            )
            requested = {c["capability_id"] for c in caps}
            qualified_caps = [c for c in qualified_caps if c["capability_id"] in requested]
            return {
                "status": "ok",
                "source": "capability_registry",
                "count": len(qualified_caps),
                "dimension": matrix["dimension"],
                "mode": matrix["mode"],
                "profile_status": matrix["profile_status"],
                "profile_sha256": matrix["profile_sha256"],
                "capabilities": qualified_caps,
            }
        if (path == "settings" or path.startswith("settings.")) and not args.get("capabilities"):
            from .settings_schema import discover_settings

            if args.get("mode", "solver") != "solver":
                return dict(status="unavailable", reason="solver_schema_only")
            return discover_settings(path, q)
        if args.get("capabilities") or args.get("path"):
            matrix = capability_matrix(
                DEFAULT_PROFILE,
                dimension=args.get("dimension", server._session_config.get("dimension", 3)),
                mode=args.get("mode", "solver"),
                backend_status=server.backend.backend_status,
            )
            term = str(args.get("path") or q).lower()
            matrix["operations"] = [
                row for row in matrix["operations"] if term in row["operation"] or term in row["path"]
            ]
            return {"status": "ok", "source": "host_profile_receipts", **matrix}
        matches = [
            {"name": s.name, "layer": s.layer, "access": s.access, "description": s.description}
            for s in TOOL_CATALOG
            if not q or q in s.name.lower() or q in s.description.lower()
        ]
        return {"status": "ok", "source": "tool_catalog", "count": len(matches), "matches": matches,
                "suggested_path": "case_graph_spec"}

    if name == "physics_check":
        return physics_check(args)

    if name == "set_workflow_phase":
        if store is None:
            return {"status": "error", "error_code": "run_not_found", "message": "Run not initialized"}
        layer = validate_layer_name(str(args["layer"]))
        if layer not in STAGES:
            return {"status": "ok", **store.set_session_layer(server.session_id, layer)}
        memory = server._recommend(layer, store)
        receipt = summary_receipt(memory)
        phase = store.set_session_layer(server.session_id, layer, memory=receipt)
        return {"status": "ok", **phase, "memory": memory}

    if name == "connect":
        req_run = server._confine(args["run_dir"], must_exist=False) if args.get("run_dir") else None
        if (
            server.backend.connected
            and server._bound_run_dir is not None
            and req_run is not None
            and req_run != server._bound_run_dir
        ):
            return {
                "status": "error",
                "error_code": "session_bound_to_other_run",
                "message": "Disconnect the current session and check its exit status before switching Runs.",
            }
        spec: dict[str, Any] = {}
        if store is None and req_run is not None:
            return {"status": "error", "error_code": "run_not_found"}
        if server.backend.backend_status == "available" and store is None:
            return {"status": "error", "error_code": "run_required"}
        if store is not None:
            job = store.get_kv("solve_job")
            if server.worker_id and not job:
                return {'status': 'error', 'error_code': 'worker_claim_required'}
            if job and (job["state"] != "running" or job.get("worker") != server.worker_id):
                return {"status": "error", "error_code": "run_reserved_for_job"}
            if job:
                store.verify_execution_owner(server.worker_id, running=True)
            integrity = store.verify_spec_snapshot_integrity()
            if server.backend.backend_status == "available":
                recheck_inputs = verify_launch_inputs(store, integrity)
            elif store.run_dir.parent.name == "runs":
                verify_live_project(store, integrity)
            elif error := server._snapshot_error(store, integrity):
                return error
            spec = integrity.get("spec") or {}
        from omp_platform.jobs.supervision import resource_limits
        limits = resource_limits(spec)
        if store is not None and server.backend.backend_status in {"available", "simulated"}:
            denied = server._require_authorized_write(store, tool_name=name, require_grant=False, block_when_interrupted=True)
            if denied:
                return denied
            store.require_task_not_stopped(integrity)
            if (store.get_recovery_state() or {}).get("halted"):
                return {"status": "error", "error_code": "recovery_halted"}
            if job and not grant_allows(store.get_active_grant(), grant_id=job['grant_id']):
                return {"status": "error", "error_code": "permission_denied"}
        if server.backend.backend_status == "available" and store is not None:
            grant_id = job['grant_id'] if job else (store.get_active_grant() or {}).get('grant_id')
            actions = set(required_solve_actions(spec, delivery=bool(job)))

            def recheck_launch():
                store.require_task_not_stopped(integrity)
                store.require_current_grant(grant_id, actions)
                recheck_inputs()

            actions.update(set(compute_required_actions(spec)) - {"deliver", "mesh"})
            for action in sorted(actions):
                denied = server._require_authorized_write(store, required_action=action, tool_name=name, block_when_interrupted=False)
                if denied:
                    return denied
        if server.backend.backend_status == "available" and store is not None:
            if server.worker_id and server.execution_meter is None:
                return {'status': 'error', 'error_code': 'worker_reservation_required'}
            if not server.backend.connected:
                resolve_confined_path(store.run_dir / "_fluent_cwd", [store.run_dir])
                store.require_external_clear()
                check_budget(
                    store.run_dir,
                    limits,
                    store.native_check_usage(task=True)["wall_seconds"],
                    admission=True,
                    cell_count=(spec.get("source") or {}).get("cell_count"),
                )
        source = spec.get("source", {})
        dim = args.get("dimension", server._session_config.get("dimension", source.get("dimension", 3)))
        cores = args.get("cores", server._session_config.get("cores", 1))
        if (
            type(dim) is not int
            or dim not in (2, 3)
            or dim != source.get("dimension", dim)
            or type(cores) is not int
            or cores < 1
            or args.get("mode", "solver") != "solver"
            or cores > limits.get("max_cores", cores)
        ):
            return {"status": "error", "error_code": "invalid_session_config"}
        config = {"dimension": dim, "cores": cores, "mode": "solver"}
        if server.backend.connected and config != server._session_config:
            return {"status": "error", "error_code": "session_config_mismatch"}
        if server.backend.backend_status == 'available' and not server.backend.connected and not server.worker_id:
            with ExitStack() as stack:
                slot = stack.enter_context(workstation_slot(**slot_requirements(spec, cores=cores)))
                remaining = limits['max_wall_seconds'] - store.native_check_usage(task=True)['wall_seconds']
                meter = stack.enter_context(store.reserve_execution('connection', cores, remaining, flexible=True))
                for action in sorted(actions):
                    denied = server._require_authorized_write(store, required_action=action, tool_name=name)
                    if denied:
                        return denied
                store.require_current_grant(grant_id, actions)

                with external_scope(slot, meter, recheck=recheck_launch):
                    res = server.backend.connect(dimension=dim, processor_count=cores, work_dir=req_run)
                server.worker_slot = slot
                server.execution_meter = meter
                server.connection_resources = stack.pop_all()
        else:
            if server.worker_id and server.backend.backend_status == 'available' and not server.backend.connected:
                from omp_platform.tx.binding import BindingError
                proof, server.worker_preview = server.worker_preview, None
                if not proof or proof[:2] != (store.run_dir, job['preview_sha256']) or proof[2].context.get('session') != config:
                    return {'status': 'error', 'error_code': 'stale_job_preview'}
                try:
                    proof[2].verify()
                except BindingError:
                    return {'status': 'error', 'error_code': 'stale_job_preview'}
                store.verify_execution_interval(job['grant_id'], actions, worker=server.worker_id)
                store.require_external_clear(continuing=True)
                def recheck_worker_launch():
                    recheck_launch()
                    proof[2].recheck()

                with external_scope(server.worker_slot, server.execution_meter, recheck=recheck_worker_launch):
                    res = server.backend.connect(dimension=dim, processor_count=cores, work_dir=req_run)
            else:
                res = server.backend.connect(dimension=dim, processor_count=cores, work_dir=req_run)
        if req_run is not None:
            server._bound_run_dir = req_run
        server._session_config = config
        return {
            "status": "ok",
            **res,
            **config,
            "bound_run_dir": str(server._bound_run_dir) if server._bound_run_dir else None,
        }

    if name == "disconnect":
        backend = server.backend
        metered = server.connection_resources is not None
        needs_proof = metered or (backend.connected and backend.backend_status == "available")
        res = {}
        try:
            res = backend.disconnect()
        except (OSError, RuntimeError, ValueError):
            # Never expose SDK diagnostics. A still-live handle must keep its Run binding.
            res = dict(connected=backend.connected, exited=False)
        finally:
            if not backend.connected:
                if metered:
                    server.release_connection(exited=res.get("exited") is True)
                else:
                    server._bound_run_dir = None
                    server._session_config = {}
        if backend.connected or res.get("exited") is False or (needs_proof and res.get("exited") is not True):
            return {
                **res,
                "status": "error",
                "error_code": "session_exit_not_verified",
                "message": "Check run_status for external holds. Do not relaunch without verified exit.",
            }
        return {"status": "ok", **res}

    return {"status": "error", "error_code": "unknown_tool", "message": f"Unhandled frame tool: {name}"}
