"""Isolated SP0 mesh adapter. All paths and boundary assignments come from a compiled L2 plan."""
from contextlib import chdir, contextmanager
import json
from pathlib import Path
import re
from threading import Event, Lock

_MESH_LAUNCH_CWD_LOCK = Lock()

import numpy as np

from omp_platform.meshing.quality import measured_mesh_quality, native_mesh_check
from omp_platform.meshing.binding import check_binding


def watertight(session, params, guard, log):
    cfg = params['recipe']
    workflow = session.workflow
    workflow.InitializeWorkflow(WorkflowType='Watertight Geometry')
    tasks = workflow.TaskObject
    def run(name, values=None):
        guard()
        log('execute',name)
        task = tasks[name]
        if values:
            task.Arguments.update_dict(values)
        if task.Execute() is False:
            raise ValueError('failed_task:'+name)
        log(name,task.Arguments.get_state())
    run('Import Geometry',dict(FileName=params['source_path'],LengthUnit='mm'))
    run('Add Local Sizing',dict(AddChild='no'))
    run('Generate the Surface Mesh',dict(SeparationRequired='Yes',SeparationAngle=40.,
        CFDSurfaceMeshControls=dict(MinSize=cfg['min_size_m']*1000,MaxSize=cfg['max_size_m']*1000)))
    describe = tasks['Describe Geometry']
    describe.UpdateChildTasks(SetupTypeChanged=False)
    describe.Arguments.update_dict({'SetupType':'The geometry consists of only fluid regions with no voids'})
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
                raise ValueError(f"ambiguous_mesh_face:{f['id']}:{hits}")
            groups[role].extend(hits)
    log('groups',groups)
    names = [z for zones in groups.values() for z in zones]
    if len(set(names)) != len(names):
        raise ValueError('shared_boundary_zone')
    kinds = [params['kinds'][role] for role,zones in groups.items() for _ in zones]
    run('Update Boundaries',dict(SelectionType='zone', BoundaryZoneList=names,
        BoundaryZoneTypeList=kinds,OldBoundaryZoneList=names,OldBoundaryZoneTypeList=['wall']*len(names)))
    run('Update Regions')
    layer = tasks['Add Boundary Layers']
    guard()
    layer.Arguments.update_dict(dict(AddChild='yes',BLControlName='inflation',OffsetMethodType='uniform',
        FirstHeight=cfg['first_height_m']*1000,NumberOfLayers=cfg['layers'],Rate=cfg['growth']))
    log('layers',layer.Arguments.get_state())
    layer.InsertCompoundChildTask()
    if len(layer.TaskList.get_state())!=1:
        raise ValueError('non_unique_prism_control')
    run('inflation')
    log('children',layer.TaskList.get_state())
    run('Generate the Volume Mesh',dict(VolumeFill='poly-hexcore',ReMergeZones='No',
        VolumeFillControls=dict(HexMaxCellLength=cfg['max_size_m']*1000)))
    from omp_platform.meshing import MESH_PROFILES
    tasks['Generate the Volume Mesh'].InsertNextTask(CommandName='ImproveVolumeMesh')
    run('Improve Volume Mesh',dict(CellQualityLimit=MESH_PROFILES[cfg['profile']].min_orthogonal_quality,
                                   VMImprovePreferences=dict(VIQualityIterations=10)))
    return groups


def normalize_zones(session, groups, params, topology):
    modify = session.settings.mesh.modify_zones
    current = topology(session)
    if len(current['cell_zones'])!=1:
        raise ValueError('expected_one_fluid_region')
    region = current['cell_zones'][0]
    if region != params['region']:
        modify.zone_name(zone_name=region,new_name=params['region'])
    for role,names in groups.items():
        before = topology(session)['boundary_zones']
        if not names or any(before.get(z)!=params['kinds'][role] for z in names):
            raise ValueError(f'boundary_type_mismatch:{role}:{names}:{before}')
        if len(names)>1:
            modify.merge_zones(zone_names=names)
            names = list(set(topology(session)['boundary_zones'])-(before.keys()-set(names)))
        if len(names)!=1:
            raise ValueError('merge_not_verified')
        if names[0]!=params['zones'][role]:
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
            if not complete.wait(timeout=5):
                raise ValueError('incomplete_native_mesh_report:' + path.name)
        finally:
            stream.unregister_callback(callback)
    finally:
        stream.stop()


def capture_mesh_check(session, path):
    with _mesh_report(session, path, re.compile(r'Done\.\s*$', re.I)):
        session.settings.mesh.check()
    return native_mesh_check(path)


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


def quality_reports(session, root):
    path = root/'native-quality.trn'
    with _mesh_report(session, path, re.compile(r'Minimum Expansion Ratio\s*=')):
        _set_mesh_check_verbosity(session, 2)
        try:
            session.settings.mesh.quality()
        finally:
            _set_mesh_check_verbosity(session, 0)
    text=path.read_bytes().decode('ascii',errors='replace')
    metrics = {}
    for label,key in [('Minimum Orthogonal Quality','min_orthogonal_quality'),('Maximum Aspect Ratio','max_aspect_ratio')]:
        match=re.search(label+r'\s*=\s*([\d.eE+-]+)',text)
        if not match:
            raise ValueError('missing_native_quality:'+key)
        metrics[key]=float(match[1])
    fields = session.fields.field_data.scalar_fields
    ranges = {name:list(map(float,fields.range(name,node_value=False)))
              for name in ('orthogonal-quality','cell-equiangle-skew','aspect-ratio')}
    (root/'ranges.json').write_text(json.dumps(ranges,allow_nan=False),encoding='utf-8')
    if (not np.isclose(ranges['orthogonal-quality'][0],metrics['min_orthogonal_quality'],rtol=1.e-5)
            or not np.isclose(ranges['aspect-ratio'][1],metrics['max_aspect_ratio'],rtol=1.e-5)):
        raise ValueError(f'inconsistent_quality_ranges:{ranges}')
    low,high = ranges['cell-equiangle-skew']
    if not 0 <= low <= high <= 1:
        raise ValueError('invalid_native_skewness')
    metrics['max_skewness']=high
    metrics['min_orthogonal_quality']=ranges['orthogonal-quality'][0]
    metrics['max_aspect_ratio']=ranges['aspect-ratio'][1]
    return metrics


def generate(plan, root, guard, topology):
    import ansys.fluent.core as pyfluent
    params = plan.ops[0].params
    recipe = params['recipe']
    host = plan.context['host']
    method = recipe['method']
    cad = method=='fluent-watertight-polyhexcore'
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
        job=BatchSubprocessRunner(allowed_executables=[sys.executable]).run_batch(
            executable=sys.executable,script_path=gmsh_volume.__file__,payload=params,work_dir=root,
            timeout_s=plan.spec_ir.extras['resource_limits'].get('max_wall_seconds',120))
        if job.status!='completed' or not job.result:
            raise ValueError(f'gmsh_{job.status}:{job.stderr_tail.splitlines()[-1:]}')
        result['generator']=job.result
    guard()
    try:
        with _MESH_LAUNCH_CWD_LOCK, chdir(root):
            session = pyfluent.launch_fluent(mode='meshing' if cad else 'solver',dimension=3,
                precision='double',processor_count=1,product_version=host['product_version'],
                cwd=str(root),start_transcript=False,ui_mode='no_gui',start_timeout=120)
    except Exception as exc:
        raise SystemError('mesh_launch_unconfirmed:'+type(exc).__name__) from exc
    try:
        if (not session.health_check.is_serving or session.get_fluent_version().value!=host['product_version'] or
                str(session.application_runtime.get_build_info().build_id)!=host['build_id']):
            raise ValueError('mesh_build_mismatch')
        log('PROBE_PASS',host)
        guard()
        if cad:
            groups = watertight(session,params,guard,log)
            guard()
            session = session.switch_to_solver()
            log('topology',topology(session))
            normalize_zones(session,groups,params,topology)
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
        result['native_check'] = capture_mesh_check(session, root / 'native-check.trn')
        result['native_quality'] = quality_reports(session,root)
        result['topology'] = topology(session)
        expected = {name:params['kinds'][r] for r,name in params['zones'].items()}
        if result['topology'] != {'cell_zones':[params['region']],'boundary_zones':expected}:
            raise ValueError(f"mesh_topology_mismatch:{result['topology']}")
        guard()
        session.settings.file.write_case(file_name=str(root/'volume.cas.h5'))
        guard()
    finally:
        try:
            session.exit()
        except Exception as exc:
            raise SystemError('owned_mesh_exit_unconfirmed') from exc
    return result
