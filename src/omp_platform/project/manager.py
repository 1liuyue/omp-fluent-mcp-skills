"""Project workspace manager: init-project, immutable inputs, double-signoff promote-geometry, and Run DAG init."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from pydantic import ValidationError

from omp_platform.security import PathSecurityError, atomic_copy_file, atomic_write_text, resolve_confined_path
from omp_platform.spec_identity import identity_fields
from omp_platform.store import FINAL_SOLUTION_FILES, RunStore, RunStoreError, sha256_file
from omp_platform.store._coordination import execution_fence
from omp_platform.store._lineage import bind_task, pending_member, publish_member
from omp_platform.tx import freeze_spec_snapshot
from omp_platform.tx.permissions import compute_required_actions
from omp_platform.convergence.criteria import convergence_plan
from omp_platform.tx.case_spec_ir import UnsupportedRoute, regional_execution_issue
from omp_platform.tx.spec_compiler import SourceBindingError, prepare_spec_snapshot
from omp_platform.utils import utc_now_iso as _utc_now
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}$")
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_INPUT_CATEGORIES = frozenset({"drawings", "geometry", "prompts", "reference", "udf"})


class ProjectError(RuntimeError):
    """Structured error raised when a project invariant or gate is violated."""

    def __init__(self, code: str, message: str, *, issues: list[dict[str, str]] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.issues = issues

    def as_dict(self) -> dict[str, Any]:
        result = {'status': 'error', 'error_code': self.code, 'message': str(self)}
        if self.issues:
            result['issues'] = self.issues
        return result


_atomic_write_text = atomic_write_text


def validate_project_slug(slug: str) -> str:
    """Validate project slug (lowercase alphanumeric, hyphen, underscore; rejects _template)."""
    cleaned = slug.strip()
    if cleaned == "_template" or not _SLUG_RE.match(cleaned):
        raise ProjectError(
            "invalid_slug",
            f"Invalid project slug {slug!r}: must match ^[a-z0-9][a-z0-9_-]{{1,62}}$ and cannot be '_template'.",
        )
    return cleaned


def _load_input_manifest(project_dir: Path) -> dict[str, Any]:
    manifest_path = project_dir / "inputs" / "input_manifest.json"
    if not manifest_path.is_file():
        return {"schema_version": 1, "entries": []}
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ProjectError('corrupt_input_manifest', 'Invalid input_manifest.json') from exc
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise ProjectError("corrupt_input_manifest", f"Invalid input_manifest.json in {project_dir}")
    return data


def _save_input_manifest(project_dir: Path, manifest: dict[str, Any]) -> None:
    manifest_path = project_dir / "inputs" / "input_manifest.json"
    _atomic_write_text(manifest_path, json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")


def init_project(
    projects_root: str | Path,
    slug: str,
    *,
    title: str | None = None,
    physics_regime: str = "incompressible-internal-rans",
) -> dict[str, Any]:
    """Create a clean, isolated project workspace under `projects_root/<slug>/`."""
    valid_slug = validate_project_slug(slug)
    root = Path(projects_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    project_dir = root / valid_slug
    if project_dir.exists():
        raise ProjectError("project_exists", f"Project directory already exists: {project_dir}")

    for rel in (
        "inputs/drawings",
        "inputs/geometry",
        "inputs/prompts",
        "inputs/reference",
        "work/geometry",
        "memory",
        "runs",
        "reports",
        "scripts",
    ):
        (project_dir / rel).mkdir(parents=True, exist_ok=True)

    spec_payload = {
        "schema_version": 1,
        "project_slug": valid_slug,
        "title": title or valid_slug,
        "physics_regime": physics_regime,
        "regime": {
            "energy": False,
            "compressible": False,
            "turbulent": True,
        },
        "fluid": {
            "name": "air",
            "density_kg_m3": 1.204,
            "viscosity_pa_s": 1.825e-5,
        },
        "operating_point": {
            "characteristic_length_m": None,
            "characteristic_velocity_m_s": None,
            "target_mass_flow_kg_s": None,
            "target_heat_load_w": None,
        },
        "tolerances": {
            "mass_balance_rel_tol": 0.001,
            "energy_balance_rel_tol": 0.01,
        },
        "resource_limits": {
            "max_cores": 4,
            "max_ram_gb": 16,
        },
    }
    _atomic_write_text(
        project_dir / "project.json",
        json.dumps(spec_payload, indent=2, ensure_ascii=False) + "\n",
    )
    _save_input_manifest(
        project_dir,
        {
            "schema_version": 1,
            "project_slug": valid_slug,
            "created_utc": _utc_now(),
            "entries": [],
        },
    )
    _atomic_write_text(
        project_dir / "README.md",
        f"# {title or valid_slug}\n\n"
        f"- Slug: `{valid_slug}`\n"
        f"- Physics regime: `{physics_regime}`\n"
        "- `inputs/` is strictly immutable; drafts belong in `work/geometry/` and enter `inputs/geometry/` only via `omp-fluent promote-geometry`.\n",
    )
    rebuild_runs_index(project_dir)

    return {
        "status": "ok",
        "project_slug": valid_slug,
        "project_dir": str(project_dir),
        "spec_file": str(project_dir / "project.json"),
    }


def register_input_file(
    project_dir: str | Path,
    src_file: str | Path,
    *,
    category: str = "geometry",
    target_name: str | None = None,
) -> dict[str, Any]:
    """Copy an external input file into immutable `inputs/<category>/` without overwriting existing files."""
    if category not in _INPUT_CATEGORIES:
        raise ProjectError("invalid_category", f"Unsupported input category {category!r}")
    proj = Path(project_dir).resolve()
    src = Path(src_file).resolve()
    if not src.is_file():
        raise ProjectError("source_not_found", f"Input source file not found: {src}")

    name = Path(target_name or src.name).name
    if not name or name in {".", ".."}:
        raise ProjectError("invalid_target_name", f"Invalid target file name: {target_name!r}")

    dst_dir = proj / "inputs" / category
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / name
    if dst.exists():
        raise ProjectError(
            "immutable_input_exists",
            f"Refusing to overwrite immutable input {dst.relative_to(proj).as_posix()}; use a new versioned filename.",
        )

    atomic_copy_file(src, dst)

    digest = sha256_file(dst)
    rel_path = dst.relative_to(proj).as_posix()
    entry = {
        "rel_path": rel_path,
        "category": category,
        "sha256": digest,
        "size_bytes": dst.stat().st_size,
        "source_type": "direct_import",
        "registered_utc": _utc_now(),
    }
    manifest = _load_input_manifest(proj)
    manifest["entries"].append(entry)
    _save_input_manifest(proj, manifest)
    return entry


def verify_inputs_integrity(project_dir: str | Path, *, observe: Callable[[Path], None] | None = None) -> dict[str, Any]:
    """Verify live SHA-256 hashes of every file registered in `inputs/input_manifest.json`."""
    proj = Path(project_dir).resolve()
    manifest = _load_input_manifest(proj)
    entries = manifest.get("entries", [])
    mismatches: list[dict[str, Any]] = []
    missing: list[str] = []

    for entry in entries:
        if not isinstance(entry, dict) or not entry.get("rel_path") or not entry.get("sha256"):
            raise ProjectError("corrupt_input_manifest", "Each input needs a relative path and SHA-256")
        rel = str(entry["rel_path"])
        expected = str(entry["sha256"])
        try:
            target = resolve_confined_path(proj / rel, [proj / "inputs"], must_exist=False)
        except PathSecurityError as exc:
            mismatches.append({"rel_path": rel, "reason": str(exc)})
            continue
        if not target.is_file():
            missing.append(rel)
            continue
        if observe:
            observe(target)
        actual = sha256_file(target)
        if actual != expected:
            mismatches.append(
                {
                    "rel_path": rel,
                    "expected_sha256": expected,
                    "actual_sha256": actual,
                }
            )

    if missing or mismatches:
        verdict = Verdict.FAIL
    elif entries:
        verdict = MECHANICAL_MAX_VERDICT
    else:
        verdict = Verdict.NOT_APPLICABLE

    return {
        "verdict": verdict.value,
        "checked_count": len(entries),
        "missing": missing,
        "mismatches": mismatches,
    }


def promote_geometry(
    project_dir: str | Path,
    draft_path: str | Path,
    *,
    dimension_check_path: str | Path,
    operator: str,
    target_name: str | None = None,
) -> dict[str, Any]:
    """Promote a geometry draft from `work/geometry/` to immutable `inputs/geometry/` after AI+human double sign-off."""
    if not operator or not operator.strip():
        raise ProjectError("missing_operator", "Non-empty operator name is required for geometry promotion.")

    proj = Path(project_dir).resolve()
    work_geom_root = proj / "work" / "geometry"
    inputs_geom_root = proj / "inputs" / "geometry"
    inputs_geom_root.mkdir(parents=True, exist_ok=True)

    try:
        safe_draft = resolve_confined_path(draft_path, [work_geom_root], must_exist=True)
        safe_check = resolve_confined_path(dimension_check_path, [work_geom_root], must_exist=True)
    except PathSecurityError as exc:
        raise ProjectError("path_security_error", str(exc)) from exc

    if not safe_draft.is_file():
        raise ProjectError("draft_not_file", f"Draft path is not a file: {safe_draft}")
    if not safe_check.is_file():
        raise ProjectError("dimension_check_not_file", f"Dimension check file not found: {safe_check}")

    try:
        dim_data = json.loads(safe_check.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ProjectError("invalid_dimension_check", f"Invalid JSON in dimension-check file: {exc}") from exc

    if not isinstance(dim_data, dict):
        raise ProjectError("invalid_dimension_check", "dimension-check file must contain a JSON object.")

    ai_check = dim_data.get("ai_check") if isinstance(dim_data.get("ai_check"), dict) else {}
    human_signoff = dim_data.get("human_signoff") if isinstance(dim_data.get("human_signoff"), dict) else {}
    ai_ok = str(ai_check.get("status", "")).strip().lower() == "verified"
    human_ok = human_signoff.get("approved") is True and bool(str(human_signoff.get("reviewer", "")).strip())
    if not (ai_ok and human_ok):
        raise ProjectError(
            "signoff_incomplete",
            "Geometry promotion requires both ai_check.status='verified' and human_signoff.approved=true with reviewer.",
        )

    draft_hash = sha256_file(safe_draft)
    declared_hash = dim_data.get("draft_sha256")
    if not isinstance(declared_hash, str) or not declared_hash.strip():
        raise ProjectError(
            "missing_draft_sha256",
            "dimension-check.json must include a non-empty 'draft_sha256' bound to the signed draft.",
        )
    if declared_hash.strip() != draft_hash:
        raise ProjectError(
            "draft_hash_mismatch",
            f"Draft SHA-256 {draft_hash} does not match dimension-check draft_sha256 {declared_hash}.",
        )

    final_name = Path(target_name or safe_draft.name).name
    if not final_name or final_name in {".", ".."}:
        raise ProjectError("invalid_target_name", f"Invalid promoted filename: {target_name!r}")

    dst = inputs_geom_root / final_name
    if dst.exists():
        raise ProjectError(
            "immutable_input_exists",
            f"Refusing to overwrite existing immutable geometry {dst.relative_to(proj).as_posix()}; bump version name.",
        )

    atomic_copy_file(safe_draft, dst)

    check_hash = sha256_file(safe_check)
    rel_path = dst.relative_to(proj).as_posix()
    entry = {
        "rel_path": rel_path,
        "category": "geometry",
        "sha256": draft_hash,
        "size_bytes": dst.stat().st_size,
        "source_type": "promoted_from_work_geometry",
        "draft_rel_path": safe_draft.relative_to(proj).as_posix(),
        "dimension_check_rel_path": safe_check.relative_to(proj).as_posix(),
        "dimension_check_sha256": check_hash,
        "human_reviewer": str(human_signoff["reviewer"]).strip(),
        "operator": operator.strip(),
        "registered_utc": _utc_now(),
    }
    manifest = _load_input_manifest(proj)
    manifest["entries"].append(entry)
    _save_input_manifest(proj, manifest)

    return {
        "status": "promoted",
        "verdict": MECHANICAL_MAX_VERDICT.value,
        "entry": entry,
    }


def _parent_state(parent):
    anchor = parent.verify_spec_snapshot_integrity()
    if not anchor['ok'] or parent.has_unresolved_transactions() or (parent.get_recovery_state() or {}).get('halted'):
        raise ValueError('parent_checkpoint_unavailable')
    parent.require_task_not_stopped(anchor)
    parent.require_external_clear()
    job = parent.get_kv('solve_job')
    if job and job['state'] not in ('completed', 'resumable'):
        raise ValueError('parent_job_active')
    return job, parent.list_transactions(), parent.list_artifacts()


def _resolve_parent_checkpoint(parent, requested):
    """Hash outside the birth fence; return file and ledger pins for enrollment."""
    from ..post.solve_evidence import verified_solution
    from ..tx.segments import CHECKPOINT_SUFFIXES, checkpoint_files, checkpoint_pin, segment_records

    root = parent.run_dir
    final = FINAL_SOLUTION_FILES['final_data']
    try:
        with parent.read_snapshot() as view:
            state = _parent_state(view)
            job, transactions, artifacts = state
            if requested:
                path = resolve_confined_path(root / requested, [root], must_exist=True)
                rel = path.relative_to(root).as_posix()
            elif (root / final).is_file() or not job:
                rel = final
            else:
                rel = None
            if rel != final:
                if not job:
                    raise ValueError('unverified_parent_segment')
                records = segment_records(view, job, transactions)
                if rel is None:
                    label = next((k for k in reversed(records) if records[k]['restartable']), None)
                    if label is None:
                        raise ValueError('no_restartable_segment')
                    rel = f'solve/checkpoints/{label}.dat.h5'
                label = Path(rel).name.removesuffix('.dat.h5')
                if (rel != f'solve/checkpoints/{label}.dat.h5' or label not in records
                        or not records[label]['restartable']):
                    raise ValueError('unverified_parent_segment')
                paths = [f'solve/checkpoints/{label}{suffix}' for suffix in CHECKPOINT_SUFFIXES]
            else:
                paths = FINAL_SOLUTION_FILES.values() if job or transactions else [rel]
        pins = {p: checkpoint_pin(root, p) for p in paths}
        if rel != final:
            digest = checkpoint_files(root, records[label])[Path(rel).name]
        elif job or transactions:
            digest = verified_solution(parent, verify_fields=True)[0]['dat_sha256']
        else:
            digest = sha256_file(root / rel)
            if not any(a['rel_path'] == rel and a['sha256'] == digest and not a['pruned'] for a in artifacts):
                raise ValueError('unregistered_parent_checkpoint')
        return rel, digest, (pins, state)
    except (KeyError, TypeError, IndexError, ValueError, OSError, RunStoreError) as exc:
        raise ProjectError('invalid_parent_checkpoint', str(exc)) from exc


def _recheck_parent(parent, rel, proof):
    from ..tx.segments import checkpoint_pin, require_retained_file

    pins, state = proof
    try:
        with parent.read_snapshot() as view, view._connect() as conn:
            require_retained_file(conn, rel)
            if (state != _parent_state(view)
                    or any(checkpoint_pin(parent.run_dir, path) != pin for path, pin in pins.items())):
                raise ValueError('parent_checkpoint_changed')
    except (KeyError, TypeError, ValueError, OSError, RunStoreError) as exc:
        raise ProjectError('parent_checkpoint_mismatch', str(exc)) from exc


def init_run_at_path(
    run_dir: str | Path, *, decision: str, run_id: str | None = None,
    from_parent: str | None = None, parent_checkpoint_rel: str | None = None,
    parent_checkpoint_sha256: str | None = None,
) -> dict[str, Any]:
    """Route both positional CLI and MCP paths through the project lifecycle."""
    target = Path(run_dir).resolve()
    if target.parent.name == "runs":
        if run_id is not None and run_id != target.name:
            raise ProjectError("run_id_mismatch", "Project run_id must match its directory name")
        return init_project_run(target.parent.parent, decision=decision, run_id=target.name,
                                from_parent=from_parent, parent_checkpoint_rel=parent_checkpoint_rel,
                                parent_checkpoint_sha256=parent_checkpoint_sha256)
    if from_parent or parent_checkpoint_rel or parent_checkpoint_sha256:
        raise ProjectError("project_required", "Branching requires a project runs/<run_id> directory")
    meta = RunStore(target).init_run(decision=decision, run_id=run_id)
    return {"status": "ok", "run_dir": str(target), "run_meta": meta, "project_bound": False}


def _manifest_digest(project: Path, *, observe=None) -> str:
    path = resolve_confined_path(project / "inputs" / "input_manifest.json", [project])
    if not path.is_file():
        raise ProjectError("input_manifest_missing", "Project input manifest is missing")
    if observe:
        observe(path)
    digest = sha256_file(path)
    if verify_inputs_integrity(project, observe=observe)["verdict"] == Verdict.FAIL.value or sha256_file(path) != digest:
        raise ProjectError("input_drift", "Registered input or manifest changed; verify project inputs")
    return digest


def _project_inputs(project: Path) -> tuple[Path, str]:
    source = resolve_confined_path(project / 'project.json', [project])
    if not source.is_file():
        raise ProjectError('project_spec_missing', 'Project requires project.json')
    return source, _manifest_digest(project)


@contextmanager
def _project_diagnostics():
    """Keep errors identical for offline inspection and actual project creation."""
    try:
        yield
    except UnsupportedRoute as exc:
        raise ProjectError('unsupported_route', str(exc), issues=exc.issues) from exc
    except SourceBindingError as exc:
        raise ProjectError('source_not_registered', str(exc)) from exc
    except ValidationError as exc:
        issues = [dict(field='.'.join(map(str, e['loc'])), code=e['type'], message=e['msg'])
                  for e in exc.errors(include_input=False, include_url=False, include_context=False)]
        raise ProjectError('invalid_specification', 'Invalid project specification', issues=issues) from exc
    except PathSecurityError as exc:
        raise ProjectError('path_security_error', str(exc)) from exc
    except (ValueError, OverflowError) as exc:
        raise ProjectError('invalid_specification', str(exc)) from exc
    except OSError as exc:
        raise ProjectError('project_io_error', str(exc)) from exc


def _regional_scope(spec: dict) -> dict:
    if spec.get('schema_version') != 3:
        return {}
    counts = {key: len(spec[key]) for key in ('materials', 'regions', 'interfaces', 'boundaries', 'sources', 'metrics')}
    if spec.get('execution') in ('regional_setup', 'regional_solve'):
        return dict(route=spec['execution'], live_execution=Verdict.UNKNOWN.value, counts=counts,
                    required_actions=compute_required_actions(spec),
                    solve_enabled=spec['execution'] == 'regional_solve')
    return dict(route='spec_only', live_execution=Verdict.BLOCKED.value, issues=[regional_execution_issue()], counts=counts)


def check_project(project_dir: str | Path) -> dict[str, Any]:
    """Inspect baseline freeze eligibility only. No Run, grant or live capability claim."""
    with _project_diagnostics():
        source, digest = _project_inputs(Path(project_dir).resolve())
        snapshot = prepare_spec_snapshot(source, input_manifest_sha256=digest)
    spec = snapshot['spec']
    route = 'legacy'
    if spec.get('schema_version') == 2:
        solve = spec.get('solution') is not None
        if 'mesh' in spec:
            route = 'mesh_then_solve' if solve else 'mesh_only'
        else:
            route = 'solve' if solve else 'load_only'
    scope = _regional_scope(spec) or dict(
        route=route,
        live_execution=Verdict.UNKNOWN.value,
        required_actions=compute_required_actions(spec),
    )
    return dict(status='ok', scope='baseline_freeze', **scope, spec_sha256=snapshot['spec_sha256'],
                convergence_plan=convergence_plan(spec) if spec.get('schema_version') in (2, 3) else [],
                input_manifest_sha256=digest, **identity_fields(snapshot))


def verify_live_project(store: RunStore, integrity: dict[str, Any], *, observe: Callable[[Path], None] | None = None) -> None:
    """Live writes require a project-bound, intact snapshot, even after a restart."""
    root = store.run_dir.parent.parent
    if not integrity["ok"]:
        raise ProjectError(integrity["error_code"], integrity["reason"])
    if (store.run_dir.parent.name != "runs" or not integrity["anchored"]
            or not integrity.get("input_manifest_sha256") or not integrity.get("spec")
            or not store.get_kv("spec_snapshot_sha256")
            or not store.get_run_meta(flush_projections=False)["spec_sha256"]):
        raise ProjectError("project_spec_required", "Create a project run with frozen inputs before live writes")
    if integrity['spec'].get('schema_version') == 3:
        from omp_platform.tx.regional_setup import setup_issues
        issues = setup_issues(integrity['spec'])
        if issues:
            raise ProjectError('unsupported_route', issues[0]['message'], issues=issues)
    source = resolve_confined_path(root / "project.json", [root])
    if observe:
        observe(source)
    if not source.is_file() or sha256_file(source) != integrity["spec_sha256"]:
        raise ProjectError("spec_drift", "Project specification changed; create a new run")
    if _manifest_digest(root, observe=observe) != integrity["input_manifest_sha256"]:
        raise ProjectError("input_drift", "Input manifest changed; create a new run")


def init_project_run(
    project_dir: str | Path,
    *,
    decision: str,
    run_id: str | None = None,
    from_parent: str | None = None,
    parent_checkpoint_rel: str | None = None,
    parent_checkpoint_sha256: str | None = None,
    remesh: bool = False,
    refinement_field: str | None = None,
    mesh_method: str | None = None,
    flow_axis: list[float] | None = None,
    study_point: dict | None = None,
    mesh_derivation: dict[str, Any] | None = None,
    task_parent: Path | None = None,
    relationship: str | None = None,
    independent_source: dict | None = None,
    task_budget: dict | None = None,
    study_core_seconds: int | None = None,
    study_definition: dict | None = None,
    published_run: Path | None = None,
) -> dict[str, Any]:
    """Initialize a staged run inside `project_dir/runs/<run_id>` with frozen spec snapshot and optional Run DAG lineage."""
    if task_budget is not None:
        from omp_platform.store._usage import validate_budget
        validate_budget(task_budget)
    proj = Path(project_dir).resolve()
    runs_root = resolve_confined_path(proj / "runs", [proj])

    rid = run_id if run_id is not None else f"run-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
    if not _RUN_ID_RE.match(rid) or ".." in rid:
        raise ProjectError("invalid_run_id", f"Invalid run_id: {rid!r}")

    run_dir = resolve_confined_path(runs_root / rid, [proj])
    with _project_diagnostics():
        project_json, manifest_digest = _project_inputs(proj)
    if not from_parent and (parent_checkpoint_rel or parent_checkpoint_sha256):
        raise ProjectError("parent_required", "A checkpoint requires a parent run")

    parent_run_id: str | None = None
    parent_ckpt_sha256: str | None = None
    parent_ckpt_used: str | None = None
    if from_parent:
        if not _RUN_ID_RE.fullmatch(from_parent) or ".." in from_parent:
            raise ProjectError("invalid_parent_run", "Invalid parent run ID")
        parent_dir = runs_root / from_parent
        try:
            parent_dir = resolve_confined_path(parent_dir, [runs_root], must_exist=True)
        except PathSecurityError as exc:
            raise ProjectError("invalid_parent_run", str(exc)) from exc
        if not (parent_dir / ".evidence" / "state.db").is_file():
            raise ProjectError("parent_run_not_initialized", f"Parent run has no state.db: {parent_dir}")
        parent = RunStore(parent_dir)
        parent_run_id = str(parent.get_run_meta(flush_projections=False)["run_id"])
        if parent_run_id != from_parent:
            raise ProjectError('invalid_parent_run', 'Parent Run identity mismatch')
        parent_ckpt_used, parent_ckpt_sha256, proof = _resolve_parent_checkpoint(parent, parent_checkpoint_rel)
        if parent_checkpoint_sha256 is not None and parent_checkpoint_sha256 != parent_ckpt_sha256:
            raise ProjectError("parent_checkpoint_mismatch", "Parent checkpoint does not match requested SHA-256")

    derivation = mesh_derivation
    if remesh:
        if mesh_derivation is not None:
            raise ProjectError('conflicting_mesh_derivation', 'Cannot combine remesh with explicit mesh_derivation')
        from ..meshing.refinement import feedback_plan
        if not from_parent or parent_ckpt_used != 'solve/final/final.dat.h5':
            raise ProjectError('verified_parent_required','Remesh requires registered final data')
        verify_live_project(parent,parent.verify_spec_snapshot_integrity())
        derivation = feedback_plan(parent,refinement_field,method=mesh_method,axis=flow_axis)
        if derivation['data_sha256'] != parent_ckpt_sha256:
            raise ProjectError('parent_checkpoint_mismatch','Verified parent data changed')
    # A snapshot alone is not runnable: both anchors are committed together by init_run.
    if study_point and (derivation or study_point.get('parent_id') != parent_run_id or
                        study_point.get('data_sha256') != parent_ckpt_sha256):
        raise ProjectError('study_parent_mismatch', 'Design point and parent evidence disagree')
    if study_point:
        control_id = study_point["control"]
        if not _RUN_ID_RE.fullmatch(control_id) or ".." in control_id:
            raise ProjectError("invalid_study_control", "Invalid control ID")
        task_parent, relationship = runs_root / control_id, "design_point"
    elif from_parent:
        task_parent, relationship = parent_dir, "remesh" if remesh or derivation else "checkpoint"
    with execution_fence():
        dependency = None
        if from_parent:
            _recheck_parent(parent, parent_ckpt_used, proof)
            dependency = dict(run_id=parent_run_id, rel_path=parent_ckpt_used, sha256=parent_ckpt_sha256)
        store = RunStore(run_dir)
        options = dict(input_manifest_sha256=manifest_digest, mesh_derivation=derivation, study_point=study_point)
        if run_dir.exists() and (not run_dir.is_dir() or any(run_dir.iterdir())):
            # Rename committed but the root publication did not. Never replace
            # existing bytes or accept another request as a retry.
            lineage = pending_member(store)
            if (not lineage or published_run or independent_source or
                    lineage['relationship'] != (relationship or 'refreeze') or
                    task_parent and str(task_parent) != lineage['parent_dir'] or
                    task_budget and task_budget != lineage['budget'] or
                    study_definition is not None and store.get_kv('study') != study_definition or
                    relationship == 'study' and study_core_seconds != lineage['study_core_seconds']):
                raise ProjectError('run_exists', f'Project run directory must be empty: {run_dir}')
            meta = store.get_run_meta(flush_projections=False)
            if (meta['decision'] != decision or meta['parent_run_id'] != parent_run_id or
                    meta['parent_checkpoint_sha256'] != parent_ckpt_sha256 or
                    lineage.get('checkpoint_dependency', dependency) != dependency or
                    not store.verify_spec_snapshot_integrity()['ok']):
                raise ProjectError('run_exists', 'Cannot resume a different or damaged Run')
            with _project_diagnostics():
                snap = prepare_spec_snapshot(project_json, **options)
            frozen = json.loads((run_dir / 'input/spec-snapshot.json').read_bytes())
            frozen.pop('frozen_at_utc')
            if frozen != snap:
                raise ProjectError('run_exists', 'Frozen specification changed before publication')
        else:
            # A killed creator can leave a partial SQLite schema, even before
            # BEGIN. Keep it outside runs/ and never expose it as a legacy Run.
            runs_root.mkdir(exist_ok=True)
            with tempfile.TemporaryDirectory(dir=proj, prefix='.freeze-') as tmp:
                stage = Path(tmp) / rid
                with _project_diagnostics():
                    snap = freeze_spec_snapshot(project_json, stage, **options)
                lineage = bind_task(store, snap, parent=task_parent, relationship=relationship,
                                    independent_source=independent_source, budget=task_budget,
                                    published_run=published_run, study_core_seconds=study_core_seconds,
                                    checkpoint_dependency=dependency)
                staged = RunStore(stage)
                meta = staged.init_run(
                    decision=decision, run_id=rid, parent_run_id=parent_run_id,
                    parent_checkpoint_sha256=parent_ckpt_sha256, spec_sha256=snap['spec_sha256'],
                    snapshot_file_sha256=snap['snapshot_file_sha256'], lineage=lineage,
                )
                if study_definition is not None:
                    staged.bind_study(study_definition)
                if run_dir.exists():
                    run_dir.rmdir()  # Only an empty directory is eligible.
                for attempt in range(8):
                    try:
                        stage.rename(run_dir)
                        break
                    except PermissionError as exc:
                        if os.name != "nt" or getattr(exc, "winerror", None) != 5 or run_dir.exists() or attempt == 7:
                            raise
                        time.sleep(0.02 * (attempt + 1))
        if not published_run:
            publish_member(store, lineage)

    # Index construction is not part of Run birth. A projection failure
    # cannot turn an already published member into a failed/retryable create.
    try:
        index = {'runs_index': str(rebuild_runs_index(proj))}
    except (OSError, sqlite3.Error, ProjectError, RunStoreError, ValueError) as exc:
        index = {'runs_index': None, 'index_error': str(exc)}

    return {
        "status": "ok",
        "run_dir": str(run_dir),
        "run_meta": meta,
        "parent_checkpoint_rel": parent_ckpt_used,
        "project_bound": True,
        "task_id": lineage["task_id"] if lineage else None,
        **identity_fields(snap),
        "required_actions": compute_required_actions(snap["spec"]),
        **_regional_scope(snap['spec']),
        **index,
    }


def prepare_continuation_run(
    source_run_dir: str | Path,
    *,
    extra_iterations: int,
    out_project_dir: str | Path | None = None,
    decision: str | None = None,
) -> dict[str, Any]:
    """Create an immutable sibling continuation project + frozen resume Run from a finished Run's final.cas.h5/dat.h5."""
    if isinstance(extra_iterations, bool) or not isinstance(extra_iterations, int) or extra_iterations <= 0:
        raise ProjectError("invalid_extra_iterations", "extra_iterations must be a positive integer")
    src_run = Path(source_run_dir).resolve(strict=True)
    if src_run.parent.name != "runs":
        raise ProjectError("invalid_run_dir", f"Require a project Run under runs/: {src_run}")
    src_store = RunStore(src_run)
    integrity = src_store.verify_spec_snapshot_integrity()
    if not integrity["ok"]:
        raise ProjectError(str(integrity.get("error_code", "invalid_snapshot")), str(integrity.get("reason", "invalid snapshot")))
    snap_path = src_run / "input" / "spec-snapshot.json"
    snap = json.loads(snap_path.read_text(encoding="utf-8"))
    raw_spec = snap.get("source_spec")
    if not isinstance(raw_spec, dict) or raw_spec.get("schema_version") != 2:
        raise ProjectError("continuation_unsupported", "In-place continuation currently supports schema_version 2 solves only")
    if not raw_spec.get("solution"):
        raise ProjectError("continuation_unsupported", "Source run has no solution schedule to continue")
    src_store.require_task_not_stopped(integrity)
    src_store.require_external_clear()
    if src_store.has_unresolved_transactions() or (src_store.get_recovery_state() or {}).get("halted"):
        raise ProjectError("unresolved_or_halted", "Source run is interrupted or halted")
    job = src_store.get_kv("solve_job")
    controlled = bool(job or src_store.list_transactions())
    if controlled:
        from omp_platform.post.solve_evidence import verified_solution

        if job and job["state"] != "completed":
            raise ProjectError("unfinished_source_job", "Source job is not complete")
        verify_live_project(src_store, integrity)
        try:
            receipt, _ = verified_solution(src_store, verify_fields=True)
        except (OSError, KeyError, TypeError, ValueError) as exc:
            raise ProjectError("invalid_final_checkpoint", str(exc)) from exc
    final_cas = resolve_confined_path(src_run / "solve" / "final" / "final.cas.h5", [src_run])
    final_dat = resolve_confined_path(src_run / "solve" / "final" / "final.dat.h5", [src_run])
    if not final_cas.is_file() or not final_dat.is_file():
        raise ProjectError("missing_final_checkpoint", "Source run requires both solve/final/final.cas.h5 and final.dat.h5")

    src_project = src_run.parent.parent
    tag = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    if out_project_dir is not None:
        target_parent = Path(out_project_dir).resolve().parent
        target_slug = Path(out_project_dir).resolve().name
    else:
        target_parent = src_project.parent
        target_slug = f"{src_project.name}-cont-{tag.lower()}"
    validate_project_slug(target_slug)
    proj_dir = Path(init_project(target_parent, target_slug)["project_dir"])
    # Preserve original case/data basenames so CFF settings/Case File matches case.name in validate_pair().
    cas_entry = register_input_file(proj_dir, final_cas, category="geometry", target_name=final_cas.name)
    dat_entry = register_input_file(proj_dir, final_dat, category="geometry", target_name=final_dat.name)
    if controlled and (receipt["cas_sha256"] != cas_entry["sha256"] or receipt["dat_sha256"] != dat_entry["sha256"]):
        raise ProjectError("invalid_final_checkpoint", "Source pair changed during continuation")

    from copy import deepcopy
    cont_spec = deepcopy(raw_spec)
    cont_spec["project_slug"] = target_slug
    cont_spec.pop("mesh", None)
    cont_source = {
        **cont_spec["source"],
        "kind": "case_data",
        "rel_path": cas_entry["rel_path"],
        "sha256": cas_entry["sha256"],
        "data_rel_path": dat_entry["rel_path"],
        "data_sha256": dat_entry["sha256"],
        "coord_unit": "m",
    }
    cont_source.pop("scale_factor", None)
    cont_spec["source"] = cont_source
    last_stage = deepcopy(cont_spec["solution"]["stages"][-1])
    last_stage["iterations"] = extra_iterations
    cont_spec["solution"]["initialization"] = "resume"
    cont_spec["solution"]["stages"] = [last_stage]
    cont_spec["origin"] = (
        f"Continuation (+{extra_iterations} iter) of {src_run.name} "
        f"(cas={cas_entry['sha256'][:12]}, dat={dat_entry['sha256'][:12]})"
    )
    (proj_dir / "project.json").write_text(json.dumps(cont_spec, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    note = decision or f"Continue {src_run.name} for +{extra_iterations} iterations"
    created = init_project_run(proj_dir, decision=note, run_id=f"continue-{tag.lower()}",
                               task_parent=src_run, relationship="continuation")
    cont_run_dir = Path(created["run_dir"])
    from omp_platform.jobs.supervision import host_budget_advisory
    advisory = host_budget_advisory(
        cont_run_dir,
        cont_spec.get("resources") or {},
        cell_count=cont_spec["source"].get("cell_count"),
    )
    return {
        "status": "ok",
        "source_run_dir": str(src_run),
        "checkpoint_origin": "cfd_transaction" if controlled else "external_files",
        "continuation_project_dir": str(proj_dir),
        "run_dir": str(cont_run_dir),
        "extra_iterations": extra_iterations,
        "required_actions": created["required_actions"],
        **identity_fields(created),
        "host_budget_advisory": advisory,
    }


def rebuild_runs_index(project_dir: str | Path) -> Path:
    """Rebuild the read-only `runs/INDEX.md` projection from each run's SQLite `state.db`."""
    from omp_platform.store.projections import _publish_index

    index_path = _publish_index(Path(project_dir).resolve())
    if index_path is None:
        raise ProjectError("projection_basis_changed", "Run index changed during rebuild")
    return index_path
