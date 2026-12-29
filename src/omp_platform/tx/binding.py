"""Materialize an execution against verified inputs. No session launch, grant or reservation here."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import hashlib
import json
from typing import Any

from ..security import resolve_confined_path
from ..security.paths import file_stamp
from ..spec_identity import canonical_digest
from ..store import RunStoreError
from ..verdicts import Verdict
from .case_spec_ir import CompiledTransactionPlan, compile_transaction_plan
from .permissions import required_solve_actions, stage_qualifications
from .qualification import evaluate_operations, verify_profile

PREVIEW_VERSION = 2
_HOST = ('build_id', 'product_version', 'profile_sha256', 'pyfluent_version')


def compute_preview_sha256(payload: dict[str, Any]) -> str:
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class BindingError(ValueError):
    def __init__(self, code, message=None, *, unavailable=False, **details):
        super().__init__(message or code)
        self.code = code
        self.unavailable = unavailable
        self.details = details


@dataclass(frozen=True, slots=True)
class ExecutionBinding:
    """Transport-independent stable evidence plus short-lived, non-serializable race witnesses."""
    plan: CompiledTransactionPlan
    _payload: str
    recheck: Callable[[], None]
    verify: Callable[[], None]
    owns: Callable[[object, object, str, ExecutionBinding], bool]

    @property
    def context(self):
        return json.loads(self._payload)


def verify_recorded_preview(store, tx, request, anchor):
    """Re-hash a versioned request as recorded, never against today's compiler or profile."""
    context = request.get('context', {})
    if 'preview_version' not in context:
        return False
    payload = dict(request, layer=tx['layer'], run_id=store.run_dir.name, spec_sha256=anchor['spec_sha256'])
    if (context['preview_version'] != PREVIEW_VERSION or not anchor.get('anchored')
            or request.get('snapshot_sha256') != anchor['snapshot_file_sha256']
            or context.get('inputs_sha256') != anchor['input_manifest_sha256']
            or compute_preview_sha256(payload) != tx['preview_sha256']):
        raise ValueError('unbound_mesh_transaction' if tx['layer'] == 'mesh' else 'invalid_recorded_preview')
    return True


def solver_source(store, spec, path):
    if spec.get("study_point", {}).get("parent_id"):
        from omp_platform.studies.study import warm_source

        path, source = warm_source(store, spec)
        return path, dict(spec, source=source)
    if "mesh" in spec:
        from omp_platform.meshing.binding import selected_mesh

        path, source = selected_mesh(store, spec)
        spec = dict(spec, source=source)
        spec.pop("mesh")
    return path, spec


def _input(store, spec, patch):
    if spec.get('schema_version') != 3 and not patch.keys() & {'load_source', 'solve_spec', 'build_mesh'}:
        return None, spec
    if spec.get('schema_version') not in (2, 3) or store.run_dir.parent.name != 'runs':
        raise BindingError('source_not_registered')
    project = store.run_dir.parent.parent
    source = spec['source']
    path = resolve_confined_path(project / source['rel_path'], [project / 'inputs'], must_exist=True)
    warm = spec.get('study_point', {}).get('parent_id')
    if 'build_mesh' in patch:
        if warm:
            raise BindingError('immutable_design_point', 'A warm point cannot remesh')
        return path, spec
    path, effective = solver_source(store, spec, path)
    if not warm and effective['source']['kind'] == 'case_data':
        from ..post.cff_pair import validate_pair
        data = resolve_confined_path(project / source['data_rel_path'], [project / 'inputs'], must_exist=True)
        if path.with_name(path.name.removesuffix('.cas.h5') + '.dat.h5') != data:
            raise BindingError('restart_mismatch', 'The solver would load a different data file')
        try:
            validate_pair(path, data, effective)
        except (ValueError, OSError, KeyError, IndexError) as exc:
            raise BindingError('restart_mismatch', str(exc)) from exc
    return path, effective


def _compile(spec, patch, path, areas):
    try:
        plan = compile_transaction_plan(spec, patch, registered_source=str(path) if path else None,
                                        boundary_areas=areas, strict_missing_areas=True)
    except ValueError as exc:
        raise BindingError('invalid_patch', str(exc)) from exc
    pre = plan.precheck
    if not plan.ops or pre['overall_verdict'] in {Verdict.BLOCKED.value, Verdict.UNKNOWN.value}:
        raise BindingError('spec_precheck_blocked', 'Patch violates frozen specification or lacks required evidence.',
                           spec_precheck=pre)
    return plan


def compile_bound_plan(store, spec, patch):
    """The admission probe uses exactly the same source and area resolution as execution."""
    path, effective = _input(store, spec, patch)
    return _compile(effective, patch, path, store.get_boundary_areas())


def _mesh_plan(store, anchor, plan, host):
    from ..meshing.binding import prior_budget_failure, sizing_advice
    prior = prior_budget_failure(store, anchor['snapshot_file_sha256'], host['profile_sha256'])
    if prior:
        raise BindingError('spec_precheck_blocked', 'Final mesh exceeded max_cells. Revise sizing or budget in a new Run.',
                           spec_precheck=dict(overall_verdict=Verdict.BLOCKED.value, checks=[prior],
                                              repairs=['create_new_run_with_revised_mesh_budget_or_sizing']))
    spec = anchor['spec']
    if spec['source']['kind'] != 'step':
        return plan
    from importlib.util import find_spec
    from ..meshing.binding import prepared_cad
    cad = prepared_cad(store, anchor)
    if spec['mesh']['method'] == 'gmsh-hxt-bl-poly' and find_spec('gmsh') is None:
        raise BindingError('gmsh_not_installed', unavailable=True)
    params = plan.ops[0].params
    return plan.bind_mesh(cad, sizing_advice(cad, params['recipe'], params['kinds']))


def _session(current, spec):
    dimension = spec.get('source', {}).get('dimension', 3)
    limit = spec.get('resource_limits', {}).get('max_cores', 1)
    config = current() or dict(dimension=dimension, mode='solver', cores=limit)
    if (config.get('mode') != 'solver' or config.get('dimension') != dimension or
            type(config.get('cores')) is not int or not 1 <= config['cores'] <= limit):
        raise BindingError('invalid_session_config')
    return dict(mode='solver', dimension=dimension, cores=config['cores'])


def _profile_context(store, backend, probe, session, spec, plan, build):
    if backend.backend_status == 'simulated' and not build:
        return {}
    try:
        if build:
            if backend.connected or backend.backend_status != 'available':
                raise BindingError('fresh_pyfluent_backend_required', unavailable=True)
            from ..meshing.execution import mesh_cores
            matrix = probe(dimension=3, mode='meshing', backend_status=backend.backend_status)
            verify_profile(matrix, dimension=3, mode='meshing')
            return dict(host={k: matrix[k] for k in _HOST},
                        session=dict(mode='meshing', dimension=3, cores=mesh_cores(spec)))
        config = _session(session, spec)
        matrix = probe(dimension=config['dimension'], mode='solver', backend_status=backend.backend_status)
        decision = evaluate_operations(plan, matrix, dimension=config['dimension'])
    except RunStoreError as exc:
        reason = str(exc).split(':', 1)[0]
        if reason == 'recovery_operation_not_verified':
            raise BindingError('verified_recovery_grant_required', str(exc)) from exc
        raise BindingError(reason, str(exc), unavailable=True) from exc
    context = dict(capabilities=decision.capabilities, session=config)
    if spec.get('schema_version') == 3:
        context.update(regional_setup=True, unverified_operations=list(decision.missing))
    elif decision.trial:
        active = store.get_active_grant()
        if not (backend.backend_status == 'available' and plan.normalized_patch == {'solve_spec': True}
                and active and {'qualify', 'solve'} <= set(active['allow_actions'])):
            raise BindingError('operation_not_verified', unavailable=True, operations=list(decision.missing),
                               reason=matrix['profile_status'])
        context['qualification_grant'] = active['grant_id']
    return context


def _study(store, spec, patch, layer):
    if store.get_kv('study'):
        raise BindingError('study_control_not_executable')
    if spec.get('schema_version') == 3:
        from ..studies.regional_study import regional_execution_pin
        return regional_execution_pin(store)
    if 'study_point' in spec:
        from ..studies.study import require_point
        require_point(store, spec['study_point'], layer)
        if patch not in ({'build_mesh': True}, {'solve_spec': True}):
            raise BindingError('immutable_design_point')


def execution_requirements(plan, *, live):
    patch = plan.normalized_patch
    if 'build_mesh' in patch:
        return {'required_actions': ['mesh', 'qualify']}
    if patch.keys() & {'solve_spec', 'regional_setup', 'initialize', 'save_reload'}:
        spec = plan.spec_ir.extras
        return dict(required_actions=required_solve_actions(spec),
                    required_stage_qualifications=stage_qualifications(spec))
    if live and 'recovery' in patch:
        return dict(required_actions=['solve', 'recover'])
    return {}


def prepare_execution(store, *, layer, patch, backend, probe, session, areas=None):
    """Compile once. Reinspect changing facts, never reconstruct the intent during execution."""
    from ..project.manager import verify_live_project
    watched = {}

    def watch(path):
        watched.setdefault(path, file_stamp(path))

    anchor = store.verify_spec_snapshot_integrity()
    if not anchor['ok']:
        raise BindingError(anchor['error_code'], anchor['reason'],
                           spec_integrity={k: v for k, v in anchor.items() if k != 'spec'})
    live = backend.backend_status != 'simulated'
    if live or store.run_dir.parent.name == 'runs':
        verify_live_project(store, anchor, observe=watch)
    spec = anchor.get('spec') or {}
    if spec.get('schema_version') == 3:
        operation = 'regional_setup' if spec.get('execution') == 'regional_setup' else 'solve_spec'
        if layer == 'mesh' and spec.get('mesh') is not None:
            operation = 'build_mesh'
        if patch.keys() != {operation} or patch[operation] is not True:
            raise BindingError('unsupported_route', f'Use only {operation}: true')
    regional_pin = _study(store, spec, patch, layer)
    cached = store.get_boundary_areas() if layer == 'solve' else None
    if cached and areas is not None and cached != areas:
        raise BindingError('boundary_area_conflict')
    if spec.get('schema_version') == 3 and areas is not None:
        raise BindingError('invalid_patch', 'Regional areas are mesh-bound')
    path, effective = _input(store, spec, patch)
    selected = effective is not spec
    if selected:
        watch(path)
        if effective['source']['kind'] == 'case_data':
            watch(path.with_name('final.dat.h5'))
    plan = _compile(effective, patch, path, cached if areas is None else areas)
    patch = plan.normalized_patch
    build = 'build_mesh' in patch
    source = effective.get('source') or {}
    if path and session() and session()['dimension'] != source['dimension']:
        raise BindingError('invalid_session_config')
    context = dict(preview_version=PREVIEW_VERSION, inputs_sha256=anchor.get('input_manifest_sha256'),
                   **execution_requirements(plan, live=live))
    if regional_pin:
        context['regional_definition_sha256'] = regional_pin
    if layer == 'solve' and 'iteration_window' in spec.get('study_point', {}):
        context['segmented_worker_required'] = True
    if layer == 'solve' or build:
        profile = _profile_context(store, backend, probe, session, effective, plan, build)
        context.update(profile)
        if build:
            plan = _mesh_plan(store, anchor, plan, profile['host'])
        elif live and 'recover' in context.get('required_actions', ()) and 'solve_spec' in patch:
            if 'recover' not in (store.get_active_grant() or {}).get('allow_actions', ()):
                raise BindingError('verified_recovery_grant_required')
    if layer == 'solve':
        # The immutable snapshot pins the original specification. Also pin the effective
        # source/region selectors, including a selected grid or a warm parent's data.
        context['binding_sha256'] = canonical_digest(dict(source=source, bindings=anchor.get('binding_sha256'),
                                                          physical=anchor.get('physical_sha256'), precheck=plan.precheck))
    root = store.run_dir
    initial_backend = backend.backend_name
    snapshot = anchor.get('snapshot_file_sha256')
    payload = json.dumps(context, allow_nan=False, sort_keys=True)

    def recheck():
        if (store.run_dir != root or backend.backend_name != initial_backend
                or (layer == 'solve' and cached != store.get_boundary_areas())
                or (snapshot and store.get_kv('spec_snapshot_sha256') != snapshot)
                or (live and layer == 'solve' and _session(session, spec) != context['session'])):
            raise BindingError('stale_preview', 'Execution binding changed')
        if any(file_stamp(p) != before for p, before in watched.items()):
            raise BindingError('stale_preview', 'Input changed during execution binding')

    def verify():
        if (layer == 'solve' or build) and live:
            current = _profile_context(store, backend, probe, session, effective, plan, build)
            if current != profile:
                raise BindingError('stale_preview', 'Execution profile changed')
        if selected:
            selected_path, resolved = solver_source(store, spec, path)
            if selected_path != path or resolved != effective:
                raise BindingError('stale_preview', 'Solver source changed')
        if build and source['kind'] == 'step':
            from ..meshing.binding import prepared_cad
            if prepared_cad(store, anchor) != plan.ops[0].params['cad']:
                raise BindingError('stale_preview', 'CAD binding changed')
        if spec.get('study_point') or spec.get('schema_version') == 3:
            if _study(store, spec, patch, layer) != regional_pin:
                raise BindingError('stale_preview', 'Study membership changed')
        fresh = store.verify_spec_snapshot_integrity()
        if not fresh['ok'] or fresh.get('snapshot_file_sha256') != snapshot:
            raise BindingError('stale_preview', 'Frozen snapshot changed')
        recheck()

    def owns(ledger, adapter, target, candidate):
        return (ledger is store and adapter is backend and layer == target
                and candidate.plan is plan and candidate._payload == payload)

    return ExecutionBinding(plan, payload, recheck, verify, owns)
