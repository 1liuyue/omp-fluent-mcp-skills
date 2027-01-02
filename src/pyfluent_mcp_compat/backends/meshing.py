"""Isolated SP0 mesh adapter. All paths and boundary assignments come from a compiled L2 plan."""
from contextlib import chdir, contextmanager
import json
from pathlib import Path
import re
from threading import Event, Lock

_MESH_LAUNCH_CWD_LOCK = Lock()

import numpy as np

from omp_platform.meshing.quality import measured_mesh_quality, native_mesh_check
from omp_platform.meshing.binding import check_binding, native_quality_readings
from omp_platform.store import RunStoreError
from .lifecycle import SessionLifetime


class _MeshFailure(ValueError):
    """An adapter-generated diagnostic safe to persist, unlike raw SDK errors."""


def watertight(session, params, guard, log):
    cfg = params['recipe']
    workflow = session.workflow
    guard()
    workflow.InitializeWorkflow(WorkflowType='Watertight Geometry')
    tasks = workflow.TaskObject
    def run(name, values=None):
        log('execute',name)
        task = tasks[name]
        if values:
            guard()
            task.Arguments.update_dict(values)
        guard()
        if task.Execute() is False:
            raise _MeshFailure('failed_task:'+name)
        log(name,task.Arguments.get_state())
    run('Import Geometry',dict(FileName=params['source_path'],LengthUnit='mm'))
    run('Add Local Sizing',dict(AddChild='no'))
    run('Generate the Surface Mesh',dict(SeparationRequired='Yes',SeparationAngle=40.,
        CFDSurfaceMeshControls=dict(MinSize=cfg['min_size_m']*1000,MaxSize=cfg['max_size_m']*1000)))
    describe = tasks['Describe Geometry']
    guard()
    describe.UpdateChildTasks(SetupTypeChanged=False)
    guard()
    describe.Arguments.update_dict({'SetupType':'The geometry consists of only fluid regions with no voids'})
    guard()
    describe.UpdateChildTasks(SetupTypeChanged=True)
    run('Describe Geometry')
    util = session.meshing_utilities
    groups = {}
    surfaces = {}
    zone_ids = util.get_face_zones(filter='*')
    log('zone_ids',zone_ids)
    for zid in zone_ids:
        name, = util.convert_zone_ids_to_name_strings(zone_id_list=[zid])
        if name.startswith('origin-'):
            continue
        bbox = util.get_bounding_box_of_zone_list(zone_id_list=[zid])
        area = util.get_face_zone_area(face_zone_id_list=[zid])
        log('face',[name,bbox,area])
        surfaces[name] = (np.asarray(bbox,float).reshape(2,3)*.001,float(area)*1e-6)
    for role,faces in params['cad']['roles'].items():
        groups[role] = []
        for f in faces:
            hits = [name for name,(bbox,area) in surfaces.items()
                    if abs(area-f['area_m2']) <= cfg['tolerance']*f['area_m2'] and
                    np.max(np.abs(bbox-f['bbox_m'])) <= cfg['tolerance']*np.sqrt(f['area_m2'])]
            if len(hits)!=1:
                raise _MeshFailure(f"ambiguous_mesh_face:{f['id']}:{hits}")
            groups[role].extend(hits)
    log('groups',groups)
    names = [z for zones in groups.values() for z in zones]
    if len(set(names)) != len(names):
        raise _MeshFailure('shared_boundary_zone')
    kinds = [params['kinds'][role] for role,zones in groups.items() for _ in zones]
    run('Update Boundaries',dict(SelectionType='zone', BoundaryZoneList=names,
        BoundaryZoneTypeList=kinds,OldBoundaryZoneList=names,OldBoundaryZoneTypeList=['wall']*len(names)))
    run('Update Regions')
    layer = tasks['Add Boundary Layers']
    guard()
    layer.Arguments.update_dict(dict(AddChild='yes',BLControlName='inflation',OffsetMethodType='uniform',
        FirstHeight=cfg['first_height_m']*1000,NumberOfLayers=cfg['layers'],Rate=cfg['growth']))
    log('layers',layer.Arguments.get_state())
    guard()
    layer.InsertCompoundChildTask()
    if len(layer.TaskList.get_state())!=1:
        raise _MeshFailure('non_unique_prism_control')
    run('inflation')
    log('children',layer.TaskList.get_state())
    run('Generate the Volume Mesh',dict(VolumeFill='poly-hexcore',ReMergeZones='No',
        VolumeFillControls=dict(HexMaxCellLength=cfg['max_size_m']*1000)))
    from omp_platform.meshing import MESH_PROFILES
    guard()
    tasks['Generate the Volume Mesh'].InsertNextTask(CommandName='ImproveVolumeMesh')
    run('Improve Volume Mesh',dict(CellQualityLimit=MESH_PROFILES[cfg['profile']].min_orthogonal_quality,
                                   VMImprovePreferences=dict(VIQualityIterations=10)))
    return groups


def normalize_zones(session, groups, params, topology, guard):
    modify = session.settings.mesh.modify_zones
    current = topology(session)
    if len(current['cell_zones'])!=1:
        raise _MeshFailure('expected_one_fluid_region')
    region = current['cell_zones'][0]
    if region != params['region']:
        guard()
        modify.zone_name(zone_name=region,new_name=params['region'])
    for role,names in groups.items():
        before = topology(session)['boundary_zones']
        if not names or any(before.get(z)!=params['kinds'][role] for z in names):
            raise _MeshFailure(f'boundary_type_mismatch:{role}:{names}:{before}')
        if len(names)>1:
            guard()
            modify.merge_zones(zone_names=names)
            names = list(set(topology(session)['boundary_zones'])-(before.keys()-set(names)))
        if len(names)!=1:
            raise _MeshFailure('merge_not_verified')
        if names[0]!=params['zones'][role]:
            guard()
            modify.zone_name(zone_name=names[0],new_name=params['zones'][role])


@contextmanager
def _mesh_report(session, path, marker):
    # The settings RPC can return before the streaming thread flushes its final line.
    # PyFluent stop() unregisters the file writer before joining that thread.
    stream = session.transcript
    complete = Event()

    def observe(chunk):
        if marker.search(chunk):
            complete.set()

    stream.start(file_name=str(path), write_to_stdout=False)
    try:
        callback = stream.register_callback(observe)
        try:
            yield
            if not complete.wait(timeout=15):
                raise _MeshFailure('incomplete_native_mesh_report:' + path.name)
        finally:
            stream.unregister_callback(callback)
    finally:
        stream.stop()


def capture_mesh_check(session, path):
    with _mesh_report(session, path, re.compile(r'Done\.\s*$', re.I)):
        session.settings.mesh.check()
    return native_mesh_check(path)


def _native_bounds(path, dimension):
    return native_bounds(path.read_bytes().decode('ascii', errors='replace'), dimension)


def native_bounds(text, dimension):
    matches = re.findall(
        r'^\s*([xyz])-coordinate:\s*min \(m\)\s*=\s*([^,\s]+),\s*max \(m\)\s*=\s*(\S+)\s*$',
        text, re.I | re.M)
    if dimension not in (2, 3) or sorted(axis.lower() for axis, _, _ in matches) != list('xyz'[:dimension]):
        raise _MeshFailure('incomplete_native_coordinate_bounds')
    bounds = np.array([[float(lo), float(hi)] for _, lo, hi in sorted(matches, key=lambda row: row[0].lower())]).T
    if not np.isfinite(bounds).all() or (bounds[1] <= bounds[0]).any():
        raise _MeshFailure('invalid_native_coordinate_bounds')
    return bounds


def checked_mesh_import(session, dimension, factor, path, guard):
    """Scale once, then require a second native check of all extrema in metres."""
    if factor is None:
        guard()
        return capture_mesh_check(session, path), None
    if factor != .001:
        raise _MeshFailure('unsupported_coordinate_conversion')
    before = path.with_suffix('.before-scale.trn')
    guard()
    capture_mesh_check(session, before)
    raw = _native_bounds(before, dimension)
    guard()
    session.settings.mesh.scale(**{f'{axis}_scale': factor for axis in 'xyz'[:dimension]})
    guard()
    native = capture_mesh_check(session, path)
    observed = _native_bounds(path, dimension)
    # Native SP0 extrema are printed with six decimals in scientific notation.
    if not np.allclose(observed, raw * factor, rtol=2e-6, atol=0.):
        raise _MeshFailure('coordinate_scale_readback_mismatch')
    return native, dict(coord_unit='mm', scale_factor=factor, bbox_raw=raw.tolist(), bbox_m=observed.tolist(),
                        before_transcript=before.read_bytes().decode('ascii', errors='replace'))


def verify_scaled_grid(native, dimension):
    """Replay all axes at import, after conversion and after reloading the saved Case."""
    conversion = native['coordinate_scale']
    raw = native_bounds(conversion['before_transcript'], dimension)
    metres = native_bounds(native['transcript'], dimension)
    reloaded = native_bounds(conversion['reload_transcript'], dimension)
    if (conversion['coord_unit'] != 'mm' or conversion['scale_factor'] != .001
            or raw.tolist() != conversion['bbox_raw'] or metres.tolist() != conversion['bbox_m']
            or not np.allclose(metres, raw * .001, rtol=2e-6, atol=0.)
            or not np.allclose(reloaded, metres, rtol=2e-6, atol=0.)):
        raise _MeshFailure('coordinate_scale_reload_mismatch')


def _set_mesh_check_verbosity(session, level: int) -> None:
    """Use native Settings API set_state() to avoid PyFluent TUI/assignment deprecation notices."""
    mesh_settings = getattr(getattr(session, 'settings', None), 'mesh', None)
    node = getattr(mesh_settings, 'check_verbosity', None)
    if node is not None and hasattr(node, 'set_state'):
        node.set_state(level)
    elif mesh_settings is not None and hasattr(mesh_settings, 'check_verbosity'):
        mesh_settings.check_verbosity = level
    else:
        session.tui.mesh.check_verbosity(level)


def quality_reports(session, root, *, guard=None):
    """The standalone native diagnostic owns its session; transactions must recheck each change."""
    path = root/'native-quality.trn'
    with _mesh_report(session, path, re.compile(r'Minimum Expansion Ratio\s*=')):
        if guard is not None:
            guard()
        _set_mesh_check_verbosity(session, 2)
        if guard is not None:
            guard()
        try:
            session.settings.mesh.quality()
        finally:
            if guard is not None:
                guard()
            _set_mesh_check_verbosity(session, 0)
    text = path.read_bytes().decode('ascii', errors='replace')
    fields = session.fields.field_data.scalar_fields
    ranges = {}
    for name in ('orthogonal-quality', 'cell-equiangle-skew', 'aspect-ratio'):
        if guard is not None:
            guard()
        ranges[name] = list(map(float, fields.range(name, node_value=False)))
    (root/'ranges.json').write_text(json.dumps(ranges,allow_nan=False),encoding='utf-8')
    return native_quality_readings(text, ranges)


def observe_volume(session, root):
    from ..universal import _mesh_inventory

    inventory = _mesh_inventory(session, root/'native-check.trn')
    cell, = inventory['cells'].values()
    if cell['kind'] != 'fluid':
        raise _MeshFailure('expected_single_fluid_zone')
    lo, hi = session.fields.field_data.scalar_fields.range('cell-volume', node_value=False)
    if not 0 < lo <= hi < float('inf'):
        raise _MeshFailure('invalid_native_volume')
    from omp_platform.meshing.native_qualification import measure_fields
    measure_fields(session.fields.solution_variable_data, inventory, lo, hi)
    return dict(source='fields.field_data.scalar_fields.range', field='cell-volume', node_value=False,
                coord_unit='m', volume_unit='m3', minimum=float(lo), maximum=float(hi), precision='double',
                coverage='all_fluid_cells', cell_count=cell['count']), inventory


def close_receipt(life, closure):
    record = {k: closure[k] for k in ('exited', 'exit_requested', 'exit_acknowledged', 'process_state',
                                      'wait_confirmed', 'exit_proof')}
    proof = closure['exit_proof']
    record['exit_proof'] = dict(host=proof['host'], boot=proof['boot'], processes=[
        dict(pid=row['pid'], process_start=row['process_start']) for row in proof['processes']])
    record['launch_id'] = life.exposure.fact['launch_id']
    return record


def _subst_source_path(value, source_path: str):
    if isinstance(value, str):
        return source_path if value == '$SOURCE_PATH' else value.replace('$SOURCE_PATH', source_path)
    if isinstance(value, list):
        return [_subst_source_path(v, source_path) for v in value]
    if isinstance(value, dict):
        return {k: _subst_source_path(v, source_path) for k, v in value.items()}
    return value


def declarative_workflow(session, params, guard, log):
    """Run a declarative Fluent Meshing workflow (Fault-tolerant Meshing or Watertight Geometry)."""
    from omp_platform.tx.spec_fields import validate_workflow_tasks
    cfg = params['recipe']
    validate_workflow_tasks(cfg['workflow_tasks'], cfg.get('part_management'))
    source_path = str(Path(params['source_path']))
    workflow = session.workflow
    wf_type = cfg['workflow_type']
    log('initialize_workflow', wf_type)
    guard()
    workflow.InitializeWorkflow(WorkflowType=wf_type)

    pm_cfg = cfg.get('part_management')
    if pm_cfg:
        guard()
        pm = session.PartManagement
        pm.InputFileChanged(
            FilePath=source_path,
            IgnoreSolidNames=bool(pm_cfg.get('ignore_solid_names', False)),
            PartPerBody=bool(pm_cfg.get('part_per_body', False)),
        )
        guard()
        session.PMFileManagement.FileManager.LoadFiles()
        copy_paths = pm_cfg.get('copy_paths')
        if copy_paths:
            guard()
            pm.Node['Meshing Model'].Copy(Paths=list(copy_paths))
        if pm_cfg.get('one_zone_per'):
            guard()
            pm.ObjectSetting['DefaultObjectSetting'].OneZonePer.set_state(pm_cfg['one_zone_per'])
        log('part_management', pm_cfg)

    tasks = workflow.TaskObject
    periodic_by_after: dict[str, list[dict]] = {}
    for pb in (cfg.get('periodic_boundaries') or []):
        from omp_platform.tx.spec_fields import PeriodicRecoveryStep
        validated = PeriodicRecoveryStep.model_validate(pb)
        periodic_by_after.setdefault(validated.after_task, []).append(validated.model_dump())

    for idx, step in enumerate(cfg['workflow_tasks']):
        task_name = step['task']
        task = tasks[task_name]
        if step.get('insert_next_task'):
            guard()
            task.InsertNextTask(CommandName=step['insert_next_task'])
        if step.get('update_child_tasks_before') is not None:
            guard()
            task.UpdateChildTasks(SetupTypeChanged=bool(step['update_child_tasks_before']))
        if 'args_sequence' in step:
            for seq_args in step['args_sequence']:
                rendered = _subst_source_path(seq_args, source_path)
                if task_name == 'Import CAD and Part Management' and rendered.get('FMDFileName') == '':
                    rendered = {**rendered, 'FMDFileName': source_path}
                guard()
                task.Arguments.set_state(rendered)
        elif 'args' in step:
            rendered = _subst_source_path(step['args'], source_path)
            if task_name == 'Import CAD and Part Management' and rendered.get('FMDFileName') == '':
                rendered = {**rendered, 'FMDFileName': source_path}
            guard()
            if step.get('use_update_dict'):
                task.Arguments.update_dict(rendered)
            else:
                task.Arguments.set_state(rendered)
        if step.get('update_child_tasks') is not None:
            guard()
            task.UpdateChildTasks(SetupTypeChanged=bool(step['update_child_tasks']))
        if step.get('add_child'):
            guard()
            task.AddChildToTask()
            guard()
            task.InsertCompoundChildTask()
            child_name = step['child_name']
            child = tasks[child_name]
            if 'child_args' in step:
                guard()
                child.Arguments.set_state(_subst_source_path(step['child_args'], source_path))
            if step.get('clear_parent_args'):
                guard()
                task.Arguments.set_state({})
            if step.get('execute_child', True):
                guard()
                if child.Execute() is False:
                    raise _MeshFailure(f'failed_task:{child_name}')
            log(f'step_{idx}:{child_name}', child.Arguments.get_state())
        elif step.get('execute', True):
            guard()
            if task.Execute() is False:
                raise _MeshFailure(f'failed_task:{task_name}')
            if step.get('insert_compound_child'):
                guard()
                task.InsertCompoundChildTask()
            log(f'step_{idx}:{task_name}', task.Arguments.get_state())
        if task_name in periodic_by_after:
            # Execute strictly typed translational/rotational periodic surface recovery (never arbitrary TUI).
            pb_steps = periodic_by_after.pop(task_name)
            lines = []
            for pb in pb_steps:
                zones_str = ' '.join(pb['zones'])
                if pb['type'] == 'translational':
                    ox, oy, oz = (float(v) for v in pb['offset'])
                    lines.append(f"/bo rps translational {pb['method']} {zones_str} , {ox:g} {oy:g} {oz:g}")
                else:
                    lines.append(f"/bo rps rotational {pb['method']} {zones_str} ,")
            journal = '\n'.join(lines) + '\n'
            try:
                anchor = tasks['Describe Geometry']
            except Exception:
                anchor = task
            guard()
            anchor.InsertNextTask(CommandName='RunCustomJournal')
            pj = tasks['Run Custom Journal']
            guard()
            pj.Arguments.set_state({'JournalString': journal})
            guard()
            if pj.Execute() is False:
                raise _MeshFailure('failed_task:periodic_boundary_recovery')
            log(f'step_{idx}:periodic_boundary_recovery', {'lines': lines})


def _post_solver_cleanup(session, cfg, topology, log, guard):
    prefixes = cfg.get('drop_zone_prefixes') or []
    if prefixes:
        current = topology(session)['boundary_zones']
        dead = sorted(z for z in current if any(z.startswith(p) for p in prefixes))
        if dead:
            log('drop_dead_zones', dead)
            for z in dead:
                guard()
                try:
                    session.settings.mesh.modify_zones.delete_zone(zone_name=z)
                except Exception:
                    guard()
                    session.tui.mesh.modify_zones.delete_zone(z)
    if cfg.get('auto_mesh_interfaces'):
        log('auto_mesh_interfaces', True)
        guard()
        session.tui.define.mesh_interfaces.create('int', 'yes', 'no')
    if cfg.get('slit_solid_interiors'):
        log('slit_solid_interiors', True)
        guard()
        session.settings.setup.boundary_conditions.slit_interior_between_diff_solids()


def generate(plan, root, guard, topology):
    import ansys.fluent.core as pyfluent
    params = plan.ops[0].params
    recipe = params['recipe']
    host = dict(guard.host)
    method = recipe['method']
    cad = method=='fluent-watertight-polyhexcore'
    declarative = cad and bool(recipe.get('workflow_tasks'))
    source = Path(params['source_path'])
    result = dict(host=host)
    def log(key,value):
        with (root/'steps.jsonl').open('a',encoding='utf-8') as f:
            print(json.dumps([key,value],default=str),file=f)
    if method=='gmsh-hxt-bl-poly':
        import sys
        from omp_platform.jobs.batch_runner import BatchSubprocessRunner
        from omp_platform.meshing import gmsh_volume
        source = root/'hybrid.msh'
        guard()
        job=BatchSubprocessRunner(allowed_executables=[sys.executable]).run_batch(
            executable=sys.executable,script_path=gmsh_volume.__file__,payload=params,work_dir=root,
            timeout_s=guard.timeout_s)
        if job.status!='completed' or not job.result:
            raise _MeshFailure(f'gmsh_{job.status}')
        result['generator']=job.result
    import tempfile
    life = SessionLifetime()
    launch_tmp = tempfile.TemporaryDirectory(prefix='omp-mesh-', ignore_cleanup_errors=True) if declarative else None
    launch_cwd = Path(launch_tmp.name) if launch_tmp is not None else root
    try:
        with _MESH_LAUNCH_CWD_LOCK, chdir(launch_cwd):
            guard()
            try:
                session = life.launch(pyfluent.launch_fluent, mode='meshing' if cad else 'solver', dimension=3,
                    precision='double', processor_count=guard.cores, product_version=host['product_version'],
                    cwd=str(launch_cwd), start_transcript=False, ui_mode='no_gui', start_timeout=180)
            except Exception as exc:
                raise SystemError('mesh_launch_unconfirmed:'+type(exc).__name__) from None
    except BaseException:
        if launch_tmp is not None:
            launch_tmp.cleanup()
        raise
    try:
        guard()
        if not session.health_check.is_serving:
            raise _MeshFailure('mesh_build_mismatch')
        guard()
        if session.get_fluent_version().value != host['product_version']:
            raise _MeshFailure('mesh_build_mismatch')
        guard()
        if str(session.application_runtime.get_build_info().build_id) != host['build_id']:
            raise _MeshFailure('mesh_build_mismatch')
        log('PROBE_PASS',host)
        guard()
        if declarative:
            declarative_workflow(session, params, guard, log)
            guard()
            session = session.switch_to_solver()
            guard()
            _post_solver_cleanup(session, recipe, topology, log, guard)
            log('topology', topology(session))
        elif cad:
            groups = watertight(session,params,guard,log)
            guard()
            session = session.switch_to_solver()
            guard()
            log('topology',topology(session))
            normalize_zones(session,groups,params,topology,guard)
        else:
            session.settings.file.read_mesh(file_name=str(source))
        guard()
        if method=='gmsh-hxt-bl-poly':
            before = root/'before.cas.h5'
            session.settings.file.write_case(file_name=str(before))
            quality = measured_mesh_quality(before,profile=recipe['profile'])
            check_binding(quality,params)
            result['before_conversion'] = quality
            guard()
            session.tui.mesh.polyhedra.options.preserve_boundary_layer(2)
            guard()
            session.tui.mesh.polyhedra.convert_domain()
        result['native_check'], conversion = checked_mesh_import(
            session, 3, recipe.get('scale_to_m'), root / 'native-check.trn', guard)
        if conversion is not None:
            result['coordinate_scale'] = conversion
            log('coordinate_scale', conversion)
        result['native_quality'] = quality_reports(session, root, guard=guard)
        result['topology'] = topology(session)
        if getattr(guard, 'native_volume', False):
            guard()
            result['native_volume'], result['inventory'] = observe_volume(session, root)
        expected = {name:params['kinds'][r] for r,name in params['zones'].items()}
        expected_regions = sorted(params['regions']) if 'regions' in params else [params['region']]
        if declarative:
            obs_cells = sorted(result['topology']['cell_zones'])
            obs_bcs = result['topology']['boundary_zones']
            if not set(expected_regions).issubset(set(obs_cells)):
                raise _MeshFailure(f"mesh_region_mismatch: expected {expected_regions}, got {obs_cells}")
            for zname, zkind in expected.items():
                if obs_bcs.get(zname) != zkind:
                    raise _MeshFailure(f"mesh_boundary_mismatch:{zname}: expected {zkind}, got {obs_bcs.get(zname)}")
        elif result['topology'] != {'cell_zones':expected_regions,'boundary_zones':expected}:
            raise _MeshFailure(f"mesh_topology_mismatch:{result['topology']}")
        guard()
        session.settings.file.write_case(file_name=str(root/'volume.cas.h5'))
        guard()
    except (_MeshFailure, RunStoreError):
        raise
    except Exception as exc:
        error = SystemError if isinstance(exc, SystemError) else RuntimeError
        raise error('mesh_rpc_failed:' + type(exc).__name__) from None
    finally:
        try:
            closure = life.close(session, wait=15)
        except Exception:
            raise SystemError('owned_mesh_exit_unconfirmed') from None
        finally:
            if launch_tmp is not None:
                import shutil
                for trn in launch_cwd.glob('fluent-*.trn'):
                    try:
                        shutil.copy2(trn, root / trn.name)
                    except OSError:
                        pass
                launch_tmp.cleanup()
        if not closure['exited']:
            raise SystemError('owned_mesh_exit_unconfirmed') from None
        if getattr(guard, 'native_volume', False):
            try:
                result['closure'] = close_receipt(life, closure)
            except (AttributeError, KeyError, TypeError):
                raise SystemError('owned_mesh_exit_unconfirmed') from None
    return result
