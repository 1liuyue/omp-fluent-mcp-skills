"""Project workspace manager: init-project, immutable inputs, double-signoff promote-geometry, and Run DAG init."""
from __future__ import annotations

import json
import re
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from omp_platform.security import PathSecurityError, atomic_copy_file, atomic_write_text, resolve_confined_path
from omp_platform.store import RunStore, sha256_file
from omp_platform.tx import freeze_spec_snapshot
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


def verify_inputs_integrity(project_dir: str | Path) -> dict[str, Any]:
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


def _resolve_parent_checkpoint(parent_dir: Path, parent_checkpoint_rel: str | None) -> tuple[str, str]:
    if parent_checkpoint_rel:
        try:
            ckpt = resolve_confined_path(parent_dir / parent_checkpoint_rel, [parent_dir], must_exist=True)
        except PathSecurityError as exc:
            raise ProjectError("invalid_parent_checkpoint", str(exc)) from exc
        if not ckpt.is_file():
            raise ProjectError("invalid_parent_checkpoint", f"Parent checkpoint is not a file: {ckpt}")
        return ckpt.relative_to(parent_dir).as_posix(), sha256_file(ckpt)

    # Never accidentally select a newer JSON receipt as the restart data.
    for subdir in (parent_dir / "solve" / "final", parent_dir / "solve" / "checkpoints"):
        candidates = [p for p in subdir.glob("*.dat.h5") if p.is_file()]
        if candidates:
            chosen = max(candidates, key=lambda p: (p.stat().st_mtime, p.name))
            return _resolve_parent_checkpoint(parent_dir, chosen.relative_to(parent_dir).as_posix())

    raise ProjectError(
        "parent_checkpoint_missing",
        f"No checkpoint or final artifact found in parent run {parent_dir.name}; pass parent_checkpoint_rel explicitly.",
    )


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


def _manifest_digest(project: Path) -> str:
    path = resolve_confined_path(project / "inputs" / "input_manifest.json", [project])
    if not path.is_file():
        raise ProjectError("input_manifest_missing", "Project input manifest is missing")
    digest = sha256_file(path)
    if verify_inputs_integrity(project)["verdict"] == Verdict.FAIL.value or sha256_file(path) != digest:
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


def compute_required_actions(spec: dict[str, Any]) -> list[str]:
    """Single source of truth for minimal required Permission Grant actions across v2 and v3 specs."""
    if isinstance(spec.get('spec'), dict) and isinstance(spec.get('schema_version'), str):
        spec = spec['spec']
    version = spec.get('schema_version')
    actions: list[str] = []
    if version == 3:
        if 'mesh' in spec:
            actions.extend(['mesh', 'qualify'])
        if spec.get('execution') in ('regional_setup', 'regional_solve') or (
            'execution' not in spec and spec.get('solution') is not None
        ):
            actions.extend(['solve', 'qualify'])
        if 'udf' in spec:
            actions.append('udf')
        if spec.get('figures'):
            actions.append('deliver')
        return list(dict.fromkeys(actions))
    if version == 2:
        if 'mesh' in spec:
            actions.extend(['mesh', 'qualify'])
        solution = spec.get('solution')
        if solution is not None:
            actions.append('solve')
            has_species = bool((spec.get('fluid') or {}).get('species')) or any(
                isinstance(m, dict) and bool(m.get('species'))
                for m in (spec.get('materials') or {}).values()
            )
            if (
                ((spec.get('source') or {}).get('dimension') == 2 and (has_species or (spec.get('physics') or {}).get('reactions')))
                or (spec.get('physics') or {}).get('time_mode') == 'transient'
                or (spec.get('physics') or {}).get('compressible') is True
            ):
                actions.append('qualify')
            if any((s.get('monitor') or {}).get('recovery') for s in solution.get('stages', [])):
                actions.append('recover')
        if spec.get('figures'):
            actions.append('deliver')
        return list(dict.fromkeys(actions)) or ['solve']
    return ['solve']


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
                physical_sha256=snapshot['physical_sha256'], input_manifest_sha256=digest)


def verify_live_project(store: RunStore, integrity: dict[str, Any]) -> None:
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
    if not source.is_file() or sha256_file(source) != integrity["spec_sha256"]:
        raise ProjectError("spec_drift", "Project specification changed; create a new run")
    if _manifest_digest(root) != integrity["input_manifest_sha256"]:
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
) -> dict[str, Any]:
    """Initialize a staged run inside `project_dir/runs/<run_id>` with frozen spec snapshot and optional Run DAG lineage."""
    proj = Path(project_dir).resolve()
    runs_root = resolve_confined_path(proj / "runs", [proj])

    rid = run_id if run_id is not None else f"run-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
    if not _RUN_ID_RE.match(rid) or ".." in rid:
        raise ProjectError("invalid_run_id", f"Invalid run_id: {rid!r}")

    run_dir = resolve_confined_path(runs_root / rid, [proj])
    if run_dir.exists() and (not run_dir.is_dir() or any(run_dir.iterdir())):
        raise ProjectError("run_exists", f"Project run directory must be empty: {run_dir}")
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
        parent_meta = RunStore(parent_dir).get_run_meta()
        parent_run_id = str(parent_meta["run_id"])
        parent_ckpt_used, parent_ckpt_sha256 = _resolve_parent_checkpoint(parent_dir, parent_checkpoint_rel)
        if parent_checkpoint_sha256 is not None and parent_checkpoint_sha256 != parent_ckpt_sha256:
            raise ProjectError("parent_checkpoint_mismatch", "Parent checkpoint does not match requested SHA-256")

    derivation = mesh_derivation
    if remesh:
        if mesh_derivation is not None:
            raise ProjectError('conflicting_mesh_derivation', 'Cannot combine remesh with explicit mesh_derivation')
        from ..meshing.refinement import feedback_plan
        if not from_parent or parent_ckpt_used != 'solve/final/final.dat.h5':
            raise ProjectError('verified_parent_required','Remesh requires registered final data')
        parent = RunStore(parent_dir)
        verify_live_project(parent,parent.verify_spec_snapshot_integrity())
        derivation = feedback_plan(parent,refinement_field,method=mesh_method,axis=flow_axis)
        if derivation['data_sha256'] != parent_ckpt_sha256:
            raise ProjectError('parent_checkpoint_mismatch','Verified parent data changed')
    # A snapshot alone is not runnable: both anchors are committed together by init_run.
    if study_point and (derivation or study_point.get('parent_id') != parent_run_id or
                        study_point.get('data_sha256') != parent_ckpt_sha256):
        raise ProjectError('study_parent_mismatch', 'Design point and parent evidence disagree')
    with _project_diagnostics():
        snap = freeze_spec_snapshot(project_json, run_dir, input_manifest_sha256=manifest_digest,
                                    mesh_derivation=derivation, study_point=study_point)
    store = RunStore(run_dir)
    meta = store.init_run(
        decision=decision,
        run_id=rid,
        parent_run_id=parent_run_id,
        parent_checkpoint_sha256=parent_ckpt_sha256,
        spec_sha256=snap["spec_sha256"],
        snapshot_file_sha256=snap["snapshot_file_sha256"],
    )
    index_path = rebuild_runs_index(proj)

    return {
        "status": "ok",
        "run_dir": str(run_dir),
        "run_meta": meta,
        "parent_checkpoint_rel": parent_ckpt_used,
        "project_bound": True,
        "physical_sha256": snap["physical_sha256"],
        "required_actions": compute_required_actions(snap["spec"]),
        **_regional_scope(snap['spec']),
        "runs_index": str(index_path),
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
    final_cas = src_run / "solve" / "final" / "final.cas.h5"
    final_dat = src_run / "solve" / "final" / "final.dat.h5"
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
    created = init_project_run(proj_dir, decision=note, run_id=f"continue-{tag.lower()}")
    cont_run_dir = Path(created["run_dir"])
    cont_store = RunStore(cont_run_dir)
    actions = created["required_actions"]
    proposal = cont_store.propose_grant(scope="write-approved", allow_actions=actions, proposed_by="cli:continue")
    from omp_platform.jobs.supervision import host_budget_advisory
    advisory = host_budget_advisory(
        cont_run_dir,
        cont_spec.get("resources") or {},
        cell_count=cont_spec["source"].get("cell_count"),
    )
    return {
        "status": "ok",
        "source_run_dir": str(src_run),
        "continuation_project_dir": str(proj_dir),
        "run_dir": str(cont_run_dir),
        "extra_iterations": extra_iterations,
        "required_actions": actions,
        "physical_sha256": created["physical_sha256"],
        "grant_proposal": proposal,
        "approval_command": proposal["approval_command"] + " --require-tty",
        "host_budget_advisory": advisory,
    }


def rebuild_runs_index(project_dir: str | Path) -> Path:
    """Rebuild the read-only `runs/INDEX.md` projection from each run's SQLite `state.db`."""
    proj = Path(project_dir).resolve()
    runs_root = proj / "runs"
    runs_root.mkdir(parents=True, exist_ok=True)

    rows: list[dict[str, Any]] = []
    for child in sorted(runs_root.iterdir()):
        if not child.is_dir():
            continue
        db_file = child / ".evidence" / "state.db"
        if not db_file.is_file():
            continue
        meta = RunStore(child).get_run_meta()
        rows.append(meta)

    lines = [
        "# Runs Index (Read-Only Projection)",
        "",
        "| run_id | parent_run_id | status | phase | decision | created_utc |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for r in rows:
        parent = r.get("parent_run_id") or "-"
        decision = str(r.get("decision", "")).replace("|", "\\|")
        lines.append(
            f"| `{r['run_id']}` | `{parent}` | `{r['status']}` | `{r['phase']}` | {decision} | `{r['created_utc']}` |"
        )
    if not rows:
        lines.append("| _(none)_ | - | - | - | - | - |")

    index_path = runs_root / "INDEX.md"
    _atomic_write_text(index_path, "\n".join(lines) + "\n")
    return index_path
