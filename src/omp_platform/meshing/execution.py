"""L2 Saga. An attempt owns a new directory and an isolated disposable session."""
from collections.abc import Callable, Mapping
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import time
from types import MappingProxyType

from .binding import (
    _MESH_FILES, _mesh_gate, _mesh_source, _verify_native_observations, _verify_topology,
    check_binding, committed_mesh_receipt,
)
from .methods import MESHING_METHODS
from .quality import CellBudgetExceeded, measured_mesh_quality
from ..jobs.supervision import workstation_slot, check_budget, slot_requirements
from ..security import resolve_confined_path
from ..store import RunStoreError, sha256_file
from ..store._external import external_scope
from ..verdicts import MECHANICAL_MAX_VERDICT, Verdict


def mesh_cores(spec):
    """Only the declarative Fluent Meshing workflow launches in parallel."""
    recipe = spec['mesh_intent']['recipe']
    if recipe['method'] == 'fluent-watertight-polyhexcore' and recipe.get('workflow_tasks'):
        return spec['resources']['cores']
    return 1


@dataclass(frozen=True, slots=True)
class MeshControl:
    """A single attempt's launch parameters and revocable authority for the next mutation."""
    _check: Callable[[], None]
    host: Mapping[str, str]
    cores: int
    timeout_s: float
    native_volume: bool = False

    def __post_init__(self):
        keys = ('product_version', 'build_id', 'profile_sha256', 'pyfluent_version')
        object.__setattr__(self, 'host', MappingProxyType({k: self.host[k] for k in keys}))

    def __call__(self):
        self._check()


def _add(pub, store, path, record=None):
    digest = None
    if record is not None:
        data = json.dumps(record, allow_nan=False, indent=2).encode()
        with resolve_confined_path(path, [store.run_dir]).open('xb') as stream:
            stream.write(data)
        digest = hashlib.sha256(data).hexdigest()
    role = 'native_mesh_volume' if path.name == 'native-volume.json' else _MESH_FILES[path.name]
    return pub.add(path.relative_to(store.run_dir).as_posix(), role,
                   path=path, expected_sha256=digest)['sha256']


def _prepare_mesh(store, backend, plan, grant, tx_id, pub, spec, params, host, recheck):
    recipe = params['recipe']
    method = recipe['method']
    limits = plan.limits
    start = time.monotonic()
    peak = None
    meter = None
    native_seconds = store.native_check_usage(task=True)['wall_seconds']

    def guard():
        nonlocal peak
        recheck()
        active = store.get_active_grant()
        anchor = store.verify_spec_snapshot_integrity()
        if (not active or active['grant_id'] != grant['grant_id'] or not {'mesh','qualify'} <= set(active['allow_actions'])
                or not anchor['ok'] or anchor['spec'] != spec):
            raise RunStoreError('mesh_authorization_or_snapshot_changed')
        store.require_task_not_stopped(anchor)
        rss,_ = check_budget(store.run_dir,limits,native_seconds + time.monotonic()-start)
        if rss is not None:
            peak = max(peak or 0, rss)
        if meter is not None:
            meter.sample(rss)
            meter.check()

    root = resolve_confined_path(store.run_dir/MESHING_METHODS[method].output_subdir/tx_id, [store.run_dir])
    check_budget(store.run_dir, limits, native_seconds, admission=True)
    root.mkdir(parents=True, exist_ok=False)
    with workstation_slot(**slot_requirements(spec)) as slot, store.reserve_execution(
            'mesh', limits.get('max_cores', 1), limits['max_wall_seconds'] - native_seconds, flexible=True) as meter:
        def authorize():
            if meter is None:
                raise RunStoreError('execution_interval_closed')
            guard()

        control = MeshControl(authorize, host=host, cores=mesh_cores(spec), timeout_s=meter.seconds,
                              native_volume=store.get_kv("domain_handoff") is not None)
        guard()
        with external_scope(slot, meter, recheck=authorize):
            result = backend.build_mesh(plan, root, control)
        guard()
    attempt_id = meter.receipt['attempt_id']
    meter = None
    if control.native_volume:
        from .native_qualification import exit_record
        try:
            result['exit'] = exit_record(store, tx_id, attempt_id, result['closure'], 'mesh')
        except Exception as exc:
            raise SystemError('owned_mesh_exit_unconfirmed') from exc
    guard()
    if result['host'] != control.host:
        raise ValueError('mesh_build_mismatch')
    _verify_topology(result, spec)
    path = root/'volume.cas.h5'
    # Pin the actual bytes before interpreting them. No artifact is visible until finalize.
    mesh_sha256 = _add(pub, store, path)
    is_multiregion = spec.get('schema_version') == 4 and 'regions' in params
    quality = measured_mesh_quality(
        path,
        profile=recipe['profile'],
        max_cells=recipe['max_cells'],
        expected_components=None if is_multiregion else 1,
        expected_cell_zones=len(params['regions']) if is_multiregion else None,
        allow_nonconformal_blocks=bool(recipe.get('auto_mesh_interfaces')),
    )
    # CFF dual-edge offsets are diagnostic distances, not Fluent equiangular skewness.
    quality['cff_diagnostics'] = quality.pop('metrics')
    quality['evidence_source'] = 'fluent_native_and_cff'
    quality['metrics'] = {**result['native_quality'], 'min_cell_volume':quality['cff_diagnostics']['min_cell_volume']}
    quality['quality_gate'] = _mesh_gate(quality, recipe)
    if method == 'external-mesh-import':
        expected = {'hex':[4],'structured-hex':[4],'tet':[2],'prism':[6],'poly':[7]}.get(recipe['topology'])
        if expected != quality['cell_types'] and not (recipe['topology']=='mixed' and len(quality['cell_types'])>1):
            raise ValueError('external_topology_mismatch')
        if spec['source'].get('cell_count') and spec['source']['cell_count'] != quality['cell_count']:
            raise ValueError('external_cell_count_mismatch')
    quality['native_report_sha256'] = _add(pub, store, root/'native-quality.trn')
    quality['native_ranges_sha256'] = _add(pub, store, root/'ranges.json')
    quality['native_check_sha256'] = _add(pub, store, root/'native-check.trn')
    _verify_native_observations(root, result, quality)
    if control.native_volume:
        from .native_qualification import validate_volume
        quality['native_volume_sha256'] = _add(pub, store, root/'native-volume.json', result['native_volume'])
        validate_volume(result['native_volume'], quality, (root/'native-check.trn').read_text('ascii', errors='replace'))
    if not recipe.get('workflow_tasks'):
        check_binding(quality,params)
    else:
        missing_zones = set(params['zones'].values()) - set(quality['zones'].keys())
        if missing_zones:
            raise ValueError(f'incomplete_boundary_coverage:{sorted(missing_zones)}')
    _add(pub, store, root/'quality.json', quality)
    if quality['non_positive_cell_count']:
        raise ValueError('negative_cell_volume')
    if 'before_conversion' in result:
        before = result['before_conversion']
        if (before['cell_count']==quality['cell_count'] or before['non_positive_cell_count']
                or 7 not in quality['cell_types'] or 6 not in before['cell_types']
                or abs(before['volume_m3']-quality['volume_m3'])>recipe['tolerance']*before['volume_m3']):
            raise ValueError('poly_conversion_not_verified')
        for name, zone in before['zones'].items():
            if abs(zone['area_m2']-quality['zones'][name]['area_m2'])>recipe['tolerance']*zone['area_m2']:
                raise ValueError('conversion_area_mismatch:'+name)
    if quality['quality_gate']['overall_verdict'] != MECHANICAL_MAX_VERDICT.value:
        raise ValueError(f"quality_gate_failed:{quality['metrics']}")
    if 'cad' in params:
        for role,kind in params['kinds'].items():
            if kind=='wall':
                depth=quality['zones'][params['zones'][role]]['adjacent_depth_median_m']
                if not 0.5 <= depth/recipe['first_height_m'] <= 2:
                    raise ValueError(f'first_layer_not_verified:{role}:{depth}')
    guard()
    signature = dict(profile_sha256=result['host']['profile_sha256'],topology=recipe.get('topology',method),
                     equations=plan.spec_ir.physics, species=plan.spec_ir.material.get('species', []),
                     precision='double', cores=control.cores)
    receipt = dict(**result,method=method,tx_id=tx_id,attempt_id=attempt_id,input_sha256=params['sha256'],
                   mesh_rel_path=path.relative_to(store.run_dir).as_posix(),mesh_sha256=mesh_sha256,
                   boundary_areas={name:z['area_m2'] for name,z in quality['zones'].items()},
                   cell_count=quality['cell_count'],quality=quality,elapsed_s=time.monotonic()-start,
                   peak_sampled_rss_bytes=peak,disk_bytes=sum(p.stat().st_size for p in root.rglob('*') if p.is_file()),
                   signature=signature,physical_qualified=False,mesh_independent=False)
    _add(pub, store, root/'selected.json', receipt)
    guard()
    return receipt


def execute_mesh(store, backend, plan, grant, tx_id, *, host, recheck):
    from ..store._publication import Publication, PublicationUncertain
    from ..store._publish_files import stamp

    baseline = 'empty-owned:' + tx_id
    try:
        anchor = store.verify_spec_snapshot_integrity()
        if not anchor['ok'] or not anchor['anchored'] or not anchor.get('input_manifest_sha256'):
            raise ValueError('mesh_snapshot_required')
        spec = anchor['spec']
        if store.get_kv("domain_handoff") is not None:
            from .domain_handoff import verify_source
            verify_source(store, anchor)
        params = plan.ops[0].params
        source = _mesh_source(store, spec)
        if (Path(params['source_path']) != source or params['sha256'] != spec['source']['sha256']
                or params['recipe'] != spec['mesh_intent']['recipe']):
            raise ValueError('mesh_input_changed')

        before = stamp(source)

        def verify_candidate():
            recheck()
            if committed_mesh_receipt(store) is not None:
                raise ValueError('mesh_already_committed_create_new_run')
            if stamp(_mesh_source(store, spec)) != before:
                raise ValueError('input_changed_during_meshing')

        verify_candidate()
        dependencies = dict(input_sha256=params['sha256'], snapshot_sha256=anchor['snapshot_file_sha256'])
        with Publication(store, 'mesh', 'cfd_transaction', tx_id=tx_id, grant_id=grant['grant_id'],
                         dependencies=dependencies, guard=verify_candidate) as pub:
            if sha256_file(source) != params['sha256']:
                raise ValueError('mesh_input_changed')
            receipt = _prepare_mesh(store, backend, plan, grant, tx_id, pub, spec, params, host, recheck)
            if sha256_file(_mesh_source(store, spec)) != params['sha256']:
                raise ValueError('input_changed_during_meshing')
            store.finalize_transaction(tx_id=tx_id, status='committed', checkpoint_ref=baseline,
                                       boundary_areas=receipt['boundary_areas'], readback=receipt, publication=pub)
    except PublicationUncertain:
        # Preserve the pending transaction and the publication journal for explicit reconciliation.
        raise
    except Exception as exc:
        # A failed acknowledgement or projection cannot undo a durable commit or trigger a new RPC.
        row, = (tx for tx in store.list_transactions() if tx['tx_id'] == tx_id)
        if row['status'] == 'committed' and not row['resolution']:
            from .binding import verified_mesh_receipt
            _, receipt = verified_mesh_receipt(store, store.verify_spec_snapshot_integrity()['spec'])
        elif row['status'] == 'pending':
            status = 'unknown-interrupted' if isinstance(exc, SystemError) or backend.connected else 'rolled_back'
            error = {'stage':'mesh','detail':str(exc)}
            if status == 'rolled_back':
                error['rollback'] = dict(verified=True, checkpoint_ref=baseline)
            if isinstance(exc, CellBudgetExceeded):
                error.update(final_cell_count=exc.measured, max_cells=exc.limit)
            store.finalize_transaction(tx_id=tx_id, status=status, checkpoint_ref=baseline, error=error)
            return dict(status=status, tx_id=tx_id, error=error, verdict=Verdict.BLOCKED.value)
        else:
            raise
    return dict(status='committed', tx_id=tx_id, readback=receipt, verdict=MECHANICAL_MAX_VERDICT.value)
