"""Small offline records built through the normal freezer and Saga, without a solver."""
import json
from pathlib import Path

import h5py

from omp_platform.jobs.convergence import Convergence
from omp_platform.post.trn_parser import stage_result
from omp_platform.project import init_project_run
from omp_platform.store import RunStore, sha256_file
from tests._demo_fixtures import prepare_synthetic_project


def freeze(root, *, figures=False, transient=False):
    from tests._demo_fixtures import planar_isothermal
    project = prepare_synthetic_project(Path(root), '01-mixing-elbow')
    raw = planar_isothermal()
    raw['figures'] = [dict(macro='contour_2d')] if figures else []
    if transient:
        raw['physics']['flow']['time_mode'] = 'transient'
        raw['execution']['stages'] = [dict(time_step_s=.1, steps=4, iterations=5,
                                          monitor=None, transient_monitor=dict(batch_time_steps=1,
                                          min_samples=8, min_window_s=.7))]
    (project / 'project.json').write_text(json.dumps(raw), encoding='utf-8')
    return RunStore(init_project_run(project, decision='offline test', run_id='trial')['run_dir'])


def queue(store, preview='P'):
    grant = store.get_active_grant()
    return store.transition_solve_job('J', 'submit', grant_id=grant['grant_id'], preview_sha256=preview)


def _transient_files(root, cfg, fluxes):
    from omp_platform.convergence.transient_metrics import scalar_metrics, stats_window
    from omp_platform.post.trn_parser import parse_transient_trn
    count, dt = cfg['steps'], cfg['time_step_s']
    window = stats_window(cfg['transient_monitor'], dt)
    batches = []
    for i in range(1, count + 1):
        path = root / 'solve' / f'step-{i}.trn'
        path.write_text('  iter continuity x-velocity y-velocity time/iter\n'
                        f" {i} 1e-5 1e-5 1e-5 0:00:01 {cfg['iterations'] - 1}\n! {i} solution is converged\n"
                        f'Flow time = {i * dt}s, time step = {i}\n')
        observed = parse_transient_trn(path, max_iter_per_step=cfg['iterations'])
        metrics = scalar_metrics(fluxes, {})
        window.observe(time_s=i*dt, inner_converged=observed['all_steps_converged'], metrics=metrics)
        batches.append(dict(stage=0, batch=i, step_count=1, steps_parsed=observed['time_step_count'],
                            total_steps_completed=i, remaining_steps=count-i, time_step_s=dt, flow_time_s=i*dt,
                            inner_iterations=observed['residual_row_count'], last_residuals=observed['last_coupled_residuals'],
                            all_inner_converged=observed['all_steps_converged'], unconverged_steps=observed['unconverged_steps'],
                            transcript=path.relative_to(root).as_posix(), transcript_sha256=sha256_file(path),
                            measurements={}, fluxes=fluxes, metrics=metrics))
    history = root / 'solve' / 'time-history.jsonl'
    history.write_text(''.join(json.dumps(row) + '\n' for row in batches))
    return dict(mode='transient', stop='time_steps_completed', steps_completed=count, completed=count,
                batches=batches, last=batches[-1]['last_residuals'], time_step_s=dt, flow_time_start_s=0.,
                flow_time_end_s=count*dt, stats_window=window.evaluate(), pathology=[], all_steps_converged=True,
                time_history_rel_path=history.relative_to(root).as_posix(), time_history_sha256=sha256_file(history))


def stage_solution(store, tx_id):
    """Move the offline solver's three synthetic outputs into its private transaction directory."""
    from omp_platform.store._publication import solution_origin, solution_stage
    root = solution_stage(store, tx_id)
    root.mkdir(parents=True)
    for name in ('final.cas.h5', 'final.dat.h5', 'reload-receipt.json'):
        (store.run_dir / 'solve/final' / name).rename(root / name)
    receipt = root / 'reload-receipt.json'
    receipt.write_text(json.dumps(dict(json.loads(receipt.read_bytes()), publication_origin=solution_origin(store, tx_id)),
                                 allow_nan=False), encoding='utf-8')
    return root


def legacy_solution(store, tx_id, readback):
    """Represent an already committed B1 ledger. Never use the current writer to manufacture a legacy commit."""
    hashes = {a['role']: a['sha256'] for a in store.list_artifacts()}
    with store._connect(write=True) as db:
        db.execute("UPDATE transactions SET status='committed', readback_json=? WHERE tx_id=? AND status='pending'",
                   (json.dumps(dict(readback, final_artifacts=hashes)), tx_id))


def planar_restart_zones(mesh):
    """Include the walls as well as the two measured ports for CFF re-import."""
    mesh.attrs['faceCount'] = 4
    cells = mesh.create_group('cells/zoneTopology')
    cells['name'], cells['id'], cells['zoneType'] = [b'elbow-fluid'], [11], [1]
    faces = mesh.create_group('faces/zoneTopology')
    faces['name'] = [b'cold-inlet;outlet;top_wall;bottom_wall']
    faces['minId'] = faces['maxId'] = [1, 2, 3, 4]
    faces['zoneType'] = [10, 5, 3, 3]
    faces['c0'], faces['c1'] = [11]*4, [0]*4


def final_files(store, *, converged=True, outlet=1., missing=False, inconsistent=False, restartable=False):
    spec = store.verify_spec_snapshot_integrity()['spec']
    root = store.run_dir
    case, data, receipt = (root / 'solve/final' / name for name in
                           ('final.cas.h5', 'final.dat.h5', 'reload-receipt.json'))
    with h5py.File(case, 'w') as handle:
        mesh = handle.create_group('meshes/1')
        if restartable:
            planar_restart_zones(mesh)
        else:
            mesh.attrs['faceCount'] = 2
            topo = mesh.create_group('faces/zoneTopology')
            topo['name'] = [b'cold-inlet;outlet']
            topo['minId'] = topo['maxId'] = [1, 2]
            topo['c1'] = [0, 0]
    with h5py.File(data, 'w') as handle:
        flux = [-1., outlet, 0., 0.] if restartable else [-1., outlet]
        ds = handle.create_dataset('results/1/phase-1/faces/SV_FLUX/1', data=flux)
        ds.attrs.update(minId=1, maxId=len(flux))
    if restartable:
        from omp_platform.post.cff_pair import validate_pair
        count = spec['source'].get('cell_count') or 2
        with h5py.File(case, 'a') as cas, h5py.File(data, 'a') as dat:
            for key in ('Version', 'Solver', 'Origin'):
                cas['settings/' + key] = dat['settings/' + key] = [b'fixture']
            dat['settings/Case File'] = [case.name.encode()]
            mesh = cas['meshes/1']
            mesh.attrs.update(cellCount=count, dimension=2)
            mesh['nodes/coords/1'] = [[0., 0.], [1., 1.]]
            mesh['cells/zoneTopology/minId'] = [1]
            mesh['cells/zoneTopology/maxId'] = [count]
            for field in ('SV_P', 'SV_U', 'SV_V'):
                dat.create_dataset(f'results/1/phase-1/cells/{field}/1', shape=(count,), dtype='f8', fillvalue=1.)
    fluxes = {'cold-inlet': dict(mass_flow_kg_s=1., pressure_pa=10.),
              'outlet': dict(mass_flow_kg_s=-outlet, pressure_pa=0.)}
    stage = spec['execution']['stages'][0]
    if stage.get('transient_monitor'):
        stages = [_transient_files(root, stage, fluxes)]
    else:
        stages = [_steady_files(root, spec, stage, fluxes, converged, missing, inconsistent)]
    payload = dict(finite_ok=True, reloaded=True, final_verified=True, setup_verified=True,
                   cas_sha256=sha256_file(case), dat_sha256=sha256_file(data), stages=stages,
                   methods={}, fluxes=fluxes)
    if stage.get('transient_monitor'):
        payload['transient_storage'] = dict(storage_rate_kg_s=0., time_window_s=stage['time_step_s'])
    if 'study_point' in spec:
        payload.update(pair=dict(cell_count=2, species=[]), methods=dict(discretization={}, coupling='simple'))
    if restartable:
        payload['pair'] = validate_pair(case, data, spec)
    receipt.write_text(json.dumps(payload, allow_nan=False), encoding='utf-8')
    return dict(source_sha256=spec['source']['sha256'], final_verified=True, stages_verified=1,
                elapsed_s=5., peak_sampled_rss_bytes=8192)


def _steady_files(root, spec, stage, fluxes, converged, missing, inconsistent):
    tracker = Convergence.from_spec(spec, 0)
    lim = stage['iterations']
    completed, batches = 0, []
    while completed < lim:
        size = min(stage['monitor']['batch_iterations'], lim - completed)
        number = len(batches) + 1
        transcript = root / 'solve' / f'batch-{number}.trn'
        value = '1e-5' if converged else '1e-2'
        dimension = spec['source']['dimension']
        velocities = ' '.join(axis + '-velocity' for axis in 'xyz'[:dimension])
        text = f'iter continuity {velocities} time/iter\n'
        terms = ' 1e-5' * dimension
        text += ''.join(f'{completed+i} {value}{terms} 0:00:00 {size-i}\n' for i in range(1, size+1))
        transcript.write_text(text, encoding='utf-8')
        actual = stage_result(transcript, size)
        completed += actual['completed']
        decision = tracker.sample(actual['last']['values'], fluxes, 0., iteration=completed)
        batches.append(dict(actual, **decision, transcript=transcript.relative_to(root).as_posix(),
                            sha256=sha256_file(transcript), age_s=0., batch=number, stage=0,
                            remaining=lim-completed, fluxes=fluxes))
        if 'study_point' in spec:
            from omp_platform.post.study_metrics import objective_window
            batches[-1]['objective_values'] = {'flow': fluxes['outlet']['mass_flow_kg_s']}
            batches[-1]['objective_window'] = objective_window(batches, spec['study_point'])
        if decision['decision'] == 'converged':
            break
    stop = 'converged' if decision['decision'] == 'converged' else 'iteration_limit'
    if inconsistent:
        batches[-1]['observables'] = {'incorrect': 19.}
    return dict(batches=[] if missing else batches, completed=completed, initial_iteration=0,
                last=actual['last'], stop=stop, pathology=[])


def solve(root, *, job=True, completed=True, figures=False, profile=None, **options):
    store = freeze(root, figures=figures)
    return solve_in(store, job=job, completed=completed, profile=profile, **options)


def solve_in(store, *, job=True, completed=True, profile=None, prequeued=False, **options):
    request, digest = {'patch': {'solve_spec': True}}, 'P'
    if profile:
        # A pre-versioned request fixture. The current writer cannot issue a v1 preview.
        from omp_platform.tx import compile_transaction_plan, compute_preview_sha256
        from omp_platform.tx.permissions import required_solve_actions, stage_qualifications
        anchor = store.verify_spec_snapshot_integrity()
        spec = anchor['spec']
        plan = compile_transaction_plan(spec, request['patch'], registered_source=spec['source']['rel_path'])
        context = dict(capabilities=profile, session=dict(mode='solver', dimension=profile['dimension'], cores=1),
                       required_actions=required_solve_actions(spec), required_stage_qualifications=stage_qualifications(spec))
        request.update(context=context, backend='pyfluent-24.2', snapshot_sha256=anchor['snapshot_file_sha256'],
                       compiled_ops=[op.to_dict() for op in plan.ops], boundary_areas=plan.boundary_areas,
                       expected_readback=plan.expected_readback)
        digest = compute_preview_sha256(dict(request, layer='solve', run_id=store.run_dir.name,
                                             spec_sha256=anchor['spec_sha256']))
    if job:
        if not prequeued:
            queue(store, digest)
        store.transition_solve_job('J', 'claim', worker='W')
    tx, _ = store.begin_transaction(layer='solve', worker='W' if job else None, preview_sha256=digest,
                                    grant_id=store.get_active_grant()['grant_id'], idempotency_key='J', request=request)
    result = final_files(store, **options)
    stage_solution(store, tx['tx_id'])
    store.finalize_transaction(tx_id=tx['tx_id'], status='committed', readback=result)
    if job and completed:
        store.transition_solve_job('J', 'completed', worker='W', detail=tx['tx_id'])
    return store
