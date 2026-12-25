"""L2 Saga. An attempt owns a new directory and an isolated disposable session."""
import json
import time
from pathlib import Path

from .binding import check_binding, committed_mesh_receipt
from .methods import MESHING_METHODS
from .quality import CellBudgetExceeded, measured_mesh_quality, native_gate
from ..jobs.supervision import workstation_slot, check_budget
from ..security import resolve_confined_path
from ..store import sha256_file
from ..verdicts import MECHANICAL_MAX_VERDICT, Verdict


def execute_mesh(store, backend, plan, grant, tx_id):
    params = plan.ops[0].params
    recipe = params['recipe']
    method = recipe['method']
    limits = plan.spec_ir.extras['resource_limits']
    start = time.monotonic()
    peak = 0
    baseline = 'empty-owned:'+tx_id
    def guard():
        nonlocal peak
        active = store.get_active_grant()
        if (not active or active['grant_id'] != grant['grant_id'] or not {'mesh','qualify'} <= set(active['allow_actions'])
                or not store.verify_spec_snapshot_integrity()['ok']):
            raise ValueError('mesh_authorization_or_snapshot_changed')
        rss,_ = check_budget(store.run_dir,limits,time.monotonic()-start)
        peak = max(peak,rss)
    try:
        root = resolve_confined_path(store.run_dir/MESHING_METHODS[method].output_subdir/tx_id,[store.run_dir],must_exist=False)
        if committed_mesh_receipt(store) is not None:
            raise ValueError('mesh_already_committed_create_new_run')
        if sha256_file(Path(params['source_path'])) != params['sha256']:
            raise ValueError('mesh_input_changed')
        check_budget(store.run_dir,limits,0,admission=True)
        root.mkdir(parents=True,exist_ok=False)
        with workstation_slot():
            guard()
            result = backend.build_mesh(plan,root,guard)
        path = root/'volume.cas.h5'
        guard()
        is_multiregion = plan.spec_ir.extras.get('schema_version') == 3 and 'regions' in params
        quality = measured_mesh_quality(
            path,
            profile=recipe['profile'],
            max_cells=recipe['max_cells'],
            expected_components=None if is_multiregion else 1,
            expected_cell_zones=len(params['regions']) if is_multiregion else None,
            allow_nonconformal_blocks=bool(recipe.get('auto_mesh_interfaces')),
        )
        # CFF dual-edge offsets are diagnostic distances, not Fluent equiangular skewness.
        quality['cff_diagnostics']=quality.pop('metrics')
        quality['evidence_source'] = 'fluent_native_and_cff'
        quality['metrics']={**result['native_quality'], 'min_cell_volume':quality['cff_diagnostics']['min_cell_volume']}
        quality['quality_gate']=native_gate(quality['metrics'],recipe['profile'],polyhedra=7 in quality['cell_types'])
        if method=='external-mesh-import':
            expected = {'hex':[4],'structured-hex':[4],'tet':[2],'prism':[6],'poly':[7]}.get(recipe['topology'])
            if expected!=quality['cell_types'] and not (recipe['topology']=='mixed' and len(quality['cell_types'])>1):
                raise ValueError('external_topology_mismatch')
            if cfg_count := plan.spec_ir.extras['source'].get('cell_count'):
                if cfg_count!=quality['cell_count']:
                    raise ValueError('external_cell_count_mismatch')
        quality['native_report_sha256']=sha256_file(root/'native-quality.trn')
        quality['native_ranges_sha256']=sha256_file(root/'ranges.json')
        quality['native_check_sha256'] = sha256_file(root / 'native-check.trn')
        (root/'quality.json').write_text(json.dumps(quality,allow_nan=False,indent=2),encoding='utf-8')
        if quality['non_positive_cell_count']:
            raise ValueError('negative_cell_volume')
        if not recipe.get('workflow_tasks'):
            check_binding(quality,params)
        else:
            missing_zones = set(params['zones'].values()) - set(quality['zones'].keys())
            if missing_zones:
                raise ValueError(f'incomplete_boundary_coverage:{sorted(missing_zones)}')
        if 'before_conversion' in result:
            before=result['before_conversion']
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
        cfg = plan.spec_ir.extras
        material = cfg.get('material_spec') or {}
        signature = dict(profile_sha256=result['host']['profile_sha256'],topology=recipe.get('topology',method),
                         equations=cfg['physics'],species=material.get('species',[]),precision='double',
                         cores=max(1, int(limits.get('max_cores', 1))))
        receipt = dict(**result,method=method,tx_id=tx_id,input_sha256=params['sha256'],
                       mesh_rel_path=path.relative_to(store.run_dir).as_posix(),mesh_sha256=sha256_file(path),
                       boundary_areas={name:z['area_m2'] for name,z in quality['zones'].items()},
                       cell_count=quality['cell_count'],quality=quality,elapsed_s=time.monotonic()-start,
                       peak_sampled_rss_bytes=peak,disk_bytes=sum(p.stat().st_size for p in root.rglob('*') if p.is_file()),
                       signature=signature,physical_qualified=False,mesh_independent=False)
        if sha256_file(Path(params['source_path']))!=params['sha256']:
            raise ValueError('input_changed_during_meshing')
        selection=root/'selected.json'
        selection.write_text(json.dumps(receipt,allow_nan=False,indent=2),encoding='utf-8')
        for file,role in [(path,'selected_mesh'), (selection,'mesh_binding'), (root/'native-check.trn','native_mesh_check')]:
            store.register_artifact(path=file,role=role,producer='cfd_transaction')
        guard()
    except Exception as exc:
        # No prior mesh or solver is ever mutated. Unselected attempt files are evidence, never solver inputs.
        status='unknown-interrupted' if isinstance(exc,SystemError) or backend.connected else 'rolled_back'
        error={'stage':'mesh','detail':str(exc)}
        if isinstance(exc, CellBudgetExceeded):
            error.update(final_cell_count=exc.measured, max_cells=exc.limit)
        store.finalize_transaction(tx_id=tx_id,status=status,checkpoint_ref=baseline,error=error)
        return dict(status=status,tx_id=tx_id,error=error,verdict=Verdict.BLOCKED.value)
    store.finalize_transaction(tx_id=tx_id,status='committed',checkpoint_ref=baseline,
                               boundary_areas=receipt['boundary_areas'],readback=receipt)
    return dict(status='committed',tx_id=tx_id,readback=receipt,verdict=MECHANICAL_MAX_VERDICT.value)
