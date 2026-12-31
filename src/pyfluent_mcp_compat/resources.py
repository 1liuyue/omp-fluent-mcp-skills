"""Read-only MCP resources with explicitly confined project identifiers."""
from __future__ import annotations

import hashlib
from inspect import signature
import json
from pathlib import Path
import re

from omp_platform.memory import MemoryError, MemoryStore
from omp_platform.security import resolve_confined_path
from .skills_ext import public_skill_files, resolve_default_skills_root

URIS = ("omp://server/manifest", "omp://schema/case-graph-v4",
        "omp://profile/host-242", "omp://memory/index")
TEMPLATE_URIS = ("omp://project/{slug}/runs",
                 "omp://project/{slug}/run/{run_id}/summary",
                 "omp://project/{slug}/run/{run_id}/residuals",
                 "omp://project/{slug}/run/{run_id}/spec")
_ID = r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}"
_PROJECT = re.compile(rf"omp://project/({_ID})/(?:runs|run/({_ID})/(summary|residuals|spec))")
_RUN_WRITES = frozenset({
    "create_run", "spec_compose", "set_workflow_phase", "cfd_transaction", "solve_control",
    "recover_tx", "figure_render", "report_build", "approve_gate", "cleanup_run", "distill_pitfall",
})


def safe_run_id(run_dir):
    name = Path(run_dir).name
    return name if re.fullmatch(_ID, name) else None


def updated_run_uris(roots, tool, arguments):
    """Map a completed mutation to the same confined names supported by read_resource."""
    if (tool not in _RUN_WRITES or not roots or not arguments.get("run_dir")
            or arguments.get("dry_run", tool == "cleanup_run")):
        return []
    run = resolve_confined_path(arguments["run_dir"], roots, must_exist=True)
    slug, run_id = run.parent.parent.name, safe_run_id(run)
    if not run_id or not re.fullmatch(_ID, slug):
        return []
    relative = Path("projects") / slug / "runs" / run_id
    if not any(run == Path(root).resolve() / relative for root in roots):
        return []
    runs, summary, residuals, spec = TEMPLATE_URIS
    changes = [summary]
    if tool in {"create_run", "cleanup_run"}:
        changes.append(runs)
    if tool in {"cfd_transaction", "solve_control", "recover_tx"}:
        changes.append(residuals)
    if tool in {"create_run", "spec_compose"}:
        changes.append(spec)
    return [template.format(slug=slug, run_id=run_id) for template in changes]


def complete_argument(allowed_roots, ref_type, ref_id, arg_name, prefix, context_args=None) -> tuple[list[str], bool]:
    """Complete identifiers only for declared parameters, without opening a RunStore."""
    from .prompts import PROMPTS

    if not allowed_roots or not all(isinstance(item, str) for item in (ref_id, arg_name, prefix)):
        return [], False
    if ref_type == "ref/resource":
        if ref_id not in TEMPLATE_URIS or "{" + arg_name + "}" not in ref_id:
            return [], False
    elif ref_type == "ref/prompt":
        if ref_id not in PROMPTS or arg_name not in signature(PROMPTS[ref_id]).parameters:
            return [], False
    else:
        return [], False

    base = Path("projects")
    if arg_name == "run_id":
        if not isinstance(context_args, dict):
            return [], False
        context = context_args
        slug = context.get("slug", context.get("project_slug"))
        if (not isinstance(slug, str) or not re.fullmatch(_ID, slug)
                or context.get("project_slug", slug) != slug):
            return [], False
        base = base / slug / "runs"
    elif arg_name not in ("slug", "project_slug"):
        return [], False

    names = set()
    for root in allowed_roots:
        try:
            directory = resolve_confined_path(base, [root], must_exist=True)
            for entry in directory.iterdir():
                if not entry.name.startswith(prefix) or not re.fullmatch(_ID, entry.name):
                    continue
                try:
                    folder = resolve_confined_path(entry, [root], must_exist=True)
                    if not folder.is_dir():
                        continue
                    if arg_name == "run_id":
                        db = resolve_confined_path(folder / ".evidence" / "state.db", [root], must_exist=True)
                        if not db.is_file():
                            continue
                    names.add(entry.name)
                except (OSError, ValueError):
                    continue
        except (OSError, ValueError):
            continue
    return sorted(names)[:100], len(names) > 100


def _digest(value):
    wire = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(wire.encode()).hexdigest()


def _profile(server):
    from .handlers_frame import _host_tree
    from .profile import DEFAULT_PROFILE, profile_status

    result = dict(available=False, api_tree_v2=dict(available=False))
    try:
        lock = server._confine(DEFAULT_PROFILE)
        status = profile_status(lock)
        result.update(exists=status["exists"], valid=status["valid"])
        if status["valid"]:
            result.update(available=True, profile_id=status["profile_id"], generated_utc=status["generated_utc"])
            tree = _host_tree(server, status["host_fingerprint"], lock)
            if tree:
                result["api_tree_v2"] = dict(available=True, node_count=len(tree.nodes), service_pack=tree.service_pack)
    except (OSError, ValueError):
        pass
    return result


def read_resource(server, uri, skills_root=None):
    if uri == URIS[0]:
        from .prompts import PROMPTS

        tools = sorted(server.list_tools(), key=lambda item: item["name"])
        root = Path(skills_root) if skills_root is not None else resolve_default_skills_root()
        files = public_skill_files(root) if root and root.is_dir() else {}
        return dict(server="omp-fluent", tool_count=len(tools), tools=[t["name"] for t in tools],
                    tool_surface_sha256=_digest(tools),
                    capabilities=dict(resources=True, image_content=True, skills_extension=bool(files),
                                      progress=True, logging=True, resource_notifications=True, elicitation=True,
                                      resource_templates=True, resource_template_count=len(TEMPLATE_URIS),
                                      prompts=True, prompt_count=len(PROMPTS), completions=True, output_schemas=True),
                    skills_digest=_digest({k: hashlib.sha256(v).hexdigest() for k, v in files.items()}))
    if uri == URIS[1]:
        from omp_platform.ir import CaseGraphSpec
        return CaseGraphSpec.model_json_schema()
    if uri == URIS[2]:
        return _profile(server)
    if uri == URIS[3]:
        try:
            root = server._confine(server.memory_root, must_exist=True)
            cards = MemoryStore(root).build_l0_index()
            keys = ("id", "title", "kind", "layer", "stage")
            return dict(available=True, cards=[{k: card[k] for k in keys} for card in cards])
        except (OSError, ValueError, MemoryError):
            return dict(available=False, cards=[])
    match = _PROJECT.fullmatch(uri)
    if not match:
        raise ValueError("unknown_resource")
    from omp_platform.post.outcomes import wire_result
    return wire_result(_project(server.allowed_roots, *match.groups()))


def _project(roots, slug, run_id, section):
    if not roots:
        raise ValueError("no_allowed_roots")
    for root in roots:
        runs = resolve_confined_path(Path("projects") / slug / "runs", [root])
        if not runs.is_dir():
            continue
        if run_id:
            store = _store(runs, run_id)
            if store is not None:
                return _section(store, section)
            continue
        rows = []
        for entry in sorted(runs.iterdir()):
            if re.fullmatch(_ID, entry.name):
                store = _store(runs, entry.name)
                if store is not None:
                    rows.append(_overview(store))
        return dict(project_slug=slug, runs=rows)
    raise ValueError("resource_not_found")


def _store(runs, run_id):
    from omp_platform.store import RunStore

    folder = resolve_confined_path(run_id, [runs])
    if not folder.is_dir():
        return None
    db = resolve_confined_path(".evidence/state.db", [folder])
    if not db.is_file():
        return None
    for suffix in ("-wal", "-shm", "-journal"):
        resolve_confined_path(str(db) + suffix, [folder])
    return RunStore(folder)


def _overview(store):
    from omp_platform.store import FINAL_SOLUTION_FILES

    with store.read_snapshot() as view:
        meta = view.get_run_meta(flush_projections=False)
        job = view.get_kv("solve_job") or {}
        registered = {a["role"]: a["rel_path"] for a in view.list_artifacts() if not a["pruned"]}
        # Presence only. Hash verification and physical signoff belong to the assessment.
        final = all(registered.get(role) == rel and resolve_confined_path(rel, [store.run_dir]).is_file()
                    for role, rel in FINAL_SOLUTION_FILES.items())
        return dict(run_id=store.run_dir.name, status=meta["status"], spec_sha256=meta.get("spec_sha256"),
                    solve_job_state=job.get("state"), has_final_solution=final)


def _section(store, section):
    from omp_platform.post.assessment import assess_facts
    from omp_platform.post.facts import read_assessment_facts

    with store.read_snapshot() as view:
        resolve_confined_path("input/spec-snapshot.json", [store.run_dir])
        if section == "residuals":
            return _residuals(view)
        if section == "spec":
            pin = view.verify_spec_snapshot_integrity()
            if not pin.get("anchored"):
                return dict(anchored=False, spec_sha256=None, physical_sha256=None, binding_sha256=None, spec=None)
            if not pin["ok"]:
                raise ValueError(pin["error_code"])
            return {k: pin.get(k) for k in ("anchored", "spec_sha256", "physical_sha256", "binding_sha256", "spec")}
        facts = read_assessment_facts(view)
    return dict(run_meta=facts.meta, solve_job=facts.job, transaction_count=len(facts.transactions),
                gates=facts.gates, assessment=assess_facts(facts))


def _batches(record):
    if record.get("batches"):
        return record["batches"]
    return next((s["batches"] for s in reversed(record.get("stages") or []) if s.get("batches")), [])


def _residuals(view):
    latest = (view.get_kv("solve_job") or {}).get("latest") or {}
    rows = _batches(latest)
    if not rows:
        with view._connect() as db:
            rows = [json.loads(row[0]) for row in db.execute(
                "SELECT detail_json FROM events WHERE phase='solve' AND action='sample' ORDER BY seq DESC LIMIT 100")]
        rows.reverse()
        if latest and (not rows or rows[-1] != latest):
            rows.append(latest)
    if not rows:
        # Terminal transactions can hold only the stage count. The verified reload
        # receipt carries their batches. Never trust a loose file under solve/final.
        from omp_platform.post.solve_evidence import terminal_observation
        rows = _batches(terminal_observation(view))
    if not rows:
        for tx in reversed(view.list_transactions()):
            if tx["layer"] == "solve" and tx["status"] == "committed":
                rows = _batches(json.loads(tx["readback_json"] or "{}"))
                if rows:
                    break
    samples = rows[-100:]
    return dict(available=bool(samples), samples=samples)
