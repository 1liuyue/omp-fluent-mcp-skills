"""Choose a compatible mesh recipe before a new Run is frozen. Never invoke a mesher."""
from __future__ import annotations

from importlib.util import find_spec
import json
import math
from pathlib import Path

from .annulus import cap_exclusions
from .binding import cad_binding, prepared_cad, sizing_advice
from ..spec_identity import canonical_digest
from ..project.manager import init_project_run, verify_live_project
from ..security import resolve_confined_path
from ..store import RunStore, sha256_file
from ..tx.spec_compiler import _unique_fields, prepare_spec_snapshot
from ..tx.spec_fields import MeshRecipe
from ..verdicts import Verdict

GMSH = "gmsh-hxt-bl-poly"
FLUENT = "fluent-watertight-polyhexcore"


def _constraints(cad, recipe, kinds, *, source):
    """Mirror each adapter's distinct face lookup, including ambiguous signatures."""
    reasons = {GMSH: cap_exclusions(cad, recipe, kinds, source), FLUENT: []}
    if source["coord_unit"] != "mm":
        # The Watertight adapter uses mm when importing CAD and scaling zones.
        reasons[FLUENT].append("watertight_import_requires_mm")
    if recipe.get("refinements"):
        reasons[FLUENT].append("local_ball_requires_gmsh")
    tol = recipe["tolerance"]
    faces = [(role,f) for role,group in cad["roles"].items() for f in group]
    low, high = ([func(f["bbox_m"][end][i] for _,f in faces) for i in range(3)]
                 for func,end in ((min,0),(max,1)))
    for ball in recipe.get("refinements", []):
        center = ball["center_m"]
        closest = [min(b,max(a,x)) for a,b,x in zip(low, high, center, strict=True)]
        if math.dist(closest,center) >= ball["radius_m"]:
            raise ValueError("refinement_outside_domain_bounds")
    for role, face in faces:
        area = face["area_m2"]
        for _, other in faces:
            if face is other:
                continue
            if (role != recipe["remaining_wall"] and
                    math.isclose(area, other["area_m2"], rel_tol=1.e-6) and
                    math.dist(face["centroid_m"], other["centroid_m"]) < 1.e-7):
                reasons[GMSH].append("ambiguous_occ_cap:" + role)
            if (abs(area-other["area_m2"]) <= tol*area and
                    all(abs(x-y) <= tol*math.sqrt(area) for a,b in zip(face["bbox_m"],other["bbox_m"],strict=True)
                        for x,y in zip(a,b,strict=True))):
                reasons[FLUENT].append("ambiguous_watertight_face:" + role)
    return {k:sorted(set(v)) for k,v in reasons.items()}


def with_step_recipe(spec, recipe):
    backend = {GMSH: "gmsh", FLUENT: "fluent-watertight"}[recipe["method"]]
    return dict(spec, mesh_intent=dict(spec["mesh_intent"], recipe=recipe, backend=backend))


def validate_local_sizes(recipe):
    """Each ball must refine the background without crossing the minimum size."""
    for ball in recipe["refinements"]:
        if not recipe["min_size_m"] <= ball["size_m"] < recipe["max_size_m"]:
            raise ValueError("local_size_outside_recipe")


def step_compatibility(cad, spec, additions):
    """Check geometric and sizing compatibility independently of runtime availability."""
    cfg = spec["mesh_intent"]["recipe"]
    if cfg["method"] not in (GMSH, FLUENT) or cfg.get("workflow_tasks") or cfg.get("workflow_type"):
        raise ValueError("expected_single_fluid_step_recipe")
    kinds = {key:value["kind"] for key,value in spec["boundaries"].items()}
    balls = cfg.get("refinements", []) + additions
    recipe = MeshRecipe.model_validate(dict(cfg, refinements=balls)).model_dump(exclude_none=True)
    validate_local_sizes(recipe)
    issues = _constraints(cad, recipe, kinds, source=spec["source"])
    return recipe, issues, kinds


def _select(cad, spec, additions, *, gmsh_installed):
    recipe, issues, kinds = step_compatibility(cad, spec, additions)
    cfg = spec["mesh_intent"]["recipe"]
    if not gmsh_installed:
        issues[GMSH] = sorted([*issues[GMSH], "gmsh_not_installed"])
    order = (cfg["method"], FLUENT if cfg["method"] == GMSH else GMSH)
    chosen = next((key for key in order if not issues[key]), None)
    decision = dict(frozen_method=cfg["method"], recommended=chosen, exclusions=issues,
                    selection_rule="retain_compatible_method_else_unique_fallback",
                    mesh_qualified=False, physical_verdict=Verdict.UNKNOWN.value)
    if chosen is None:
        return dict(decision, status="blocked", reason="no_compatible_mesh_method")
    recipe["method"] = chosen
    return dict(decision, status="advisory", recipe=recipe, sizing=sizing_advice(cad, recipe, kinds))


def frozen_step(run_dir, *, for_mesh=False):
    """Resolve a single frozen STEP without probing or launching external software."""
    requested = Path(run_dir).absolute()
    run = resolve_confined_path(requested, [requested.parent.parent], must_exist=True)
    if (run.parent.name != "runs" or not resolve_confined_path(run/".evidence/state.db", [run]).is_file()
            or not resolve_confined_path(run/"input/spec-snapshot.json", [run]).is_file()):
        raise ValueError("project_run_required")
    store = RunStore(run)
    anchor = store.verify_spec_snapshot_integrity()
    verify_live_project(store, anchor)
    spec = anchor["spec"]
    point = spec.get('study_point')
    if (spec.get('schema_version') != 4 or spec['source']['kind'] != 'cad'
            or Path(spec['source']['rel_path']).suffix.lower() not in ('.step', '.stp')
            or not spec.get('mesh_intent', {}).get('recipe') or store.has_unresolved_transactions()
            or store.get_kv('study') or (point and (not for_mesh or point.get('parent_id')))):
        raise ValueError('require_resolved_single_fluid_step_run')
    if point:
        from ..studies.study import require_point
        require_point(store, point, 'mesh')
    project = run.parent.parent
    source = resolve_confined_path(project/spec["source"]["rel_path"], [project/"inputs"], must_exist=True)
    if sha256_file(source) != spec["source"]["sha256"]:
        raise ValueError("mesh_source_changed")
    return store, anchor, source


def prepare_cad(run_dir, executable):
    """Explicit external inspection. Ordinary previews may only consume the frozen result."""
    from ..store._coordination import execution_fence

    store, anchor, source = frozen_step(run_dir, for_mesh=True)
    spec = anchor['spec']
    store.require_task_not_stopped(anchor)
    if store.get_kv('task_cad_binding') is None:
        if not executable or not Path(executable).is_file():
            raise ValueError('freecadcmd_not_found')
        cad = cad_binding(source, spec, executable)
        verify_live_project(store, anchor)
        evidence = dict(snapshot_sha256=anchor['snapshot_file_sha256'], source_sha256=spec['source']['sha256'],
                        cad=cad, cad_sha256=canonical_digest(cad))
        with execution_fence():
            current = store.verify_spec_snapshot_integrity()
            if not current['ok'] or current.get('snapshot_file_sha256') != evidence['snapshot_sha256']:
                raise ValueError('mesh_snapshot_required')
            if store.has_unresolved_transactions():
                raise ValueError('writes_frozen_interrupted')
            store.require_task_not_stopped(current)
            store._write_metadata('task_cad_binding', evidence, immutable=True)
    cad = prepared_cad(store, anchor)
    return dict(status='prepared', snapshot_sha256=anchor['snapshot_file_sha256'], cad_sha256=canonical_digest(cad))


def route_step(run_dir, executable, *, refinements=None, new_run=None):
    """Use only the registered STEP of the explicitly named Run and create no grants."""
    store, anchor, source = frozen_step(run_dir)
    spec = anchor["spec"]
    run = store.run_dir
    project = run.parent.parent
    extras = []
    if refinements is not None:
        extras = json.loads(Path(refinements).read_bytes(), object_pairs_hook=_unique_fields)
        if not isinstance(extras, list) or not extras:
            raise ValueError("nonempty_local_sizing_list_required")
    if not executable or not Path(executable).is_file():
        raise ValueError("freecadcmd_not_found")
    cad = cad_binding(source, spec, executable)
    result = _select(cad, spec, extras, gmsh_installed=find_spec("gmsh") is not None)
    origin = dict(run_id=run.name, snapshot_sha256=anchor["snapshot_file_sha256"], spec_sha256=anchor["spec_sha256"],
                  input_manifest_sha256=anchor["input_manifest_sha256"], step_sha256=spec["source"]["sha256"])
    result.update(origin=origin, scope="step_recipe_compatibility", requires_mesh_preview=True)
    if result["status"] == "blocked":
        return result
    derivation = dict(route_source=origin, mesh=result["recipe"], exclusions=result["exclusions"])
    # Validate against the same compiler used by init_project_run, even in advisory mode.
    proposed = prepare_spec_snapshot(project/"project.json", input_manifest_sha256=anchor["input_manifest_sha256"],
                                     mesh_derivation=derivation)
    if proposed["spec"] != with_step_recipe(spec, result["recipe"]) or sha256_file(source) != origin["step_sha256"]:
        raise ValueError("route_would_change_other_settings")
    verify_live_project(store, anchor)
    if new_run is not None:
        if store.has_unresolved_transactions():
            raise ValueError("unresolved_source_transaction")
        result["prepared"] = init_project_run(project, decision="Select compatible STEP mesh recipe",
                                              run_id=new_run, mesh_derivation=derivation)
    return result
