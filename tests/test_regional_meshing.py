"""Run OCC and the external mesher, never Fluent or an approval command."""
from contextlib import redirect_stdout
from copy import deepcopy
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from omp_fluent_mcp.cli import main
from omp_platform.meshing.gmsh_regional import _equivolume_ratio, _screen_tetrahedra
from omp_platform.meshing.regional import prepare_regional_mesh
from omp_platform.project import init_project, init_project_run, register_input_file, verify_inputs_integrity
from omp_platform.store import RunStore, sha256_file
from omp_platform.tx import compile_transaction_plan
from pyfluent_mcp_compat.backends.pyfluent_backend import UnavailableFluentBackend
from pyfluent_mcp_compat.server import OmpMcpServer


def assembly(root, *, offset=0., curved=False, two_ports=False):
    import gmsh
    project = Path(init_project(root, 'multibody')['project_dir'])
    source = root/'assembly.step'
    gmsh.initialize(readConfigFiles=False, interruptible=False)
    try:
        gmsh.option.setNumber('General.Terminal', 0)
        occ = gmsh.model.occ
        if curved:
            occ.addCylinder(0, 0, 0, 10, 0, 0, 4)
            occ.addCylinder(10, 0, 0, 10, 0, 0, 4)
        elif two_ports:
            block = occ.addBox(0, 0, 0, 10, 6, 8)
            notch = occ.addBox(3, 3, 0, 4, 3, 8)
            occ.cut([(3, block)], [(3, notch)])
            occ.addBox(0, 6, 0, 10, 4, 8)
        else:
            # Identical volumes deliberately listed in reverse physical order.
            for y in (8, 4+offset, 0):
                occ.addBox(0, y, 0, 10, 4, 8)
        occ.synchronize()
        gmsh.write(str(source))
    finally:
        gmsh.finalize()
    entry = register_input_file(project, source)
    task = root/'request.txt'
    task.write_text('independent thermal assembly')
    register_input_file(project, task, category='prompts')
    raw = dict(schema_version=3, execution='regional_solve', confirmed=True, origin='Cartesian or curved layer test',
               source=dict(kind='step', rel_path=entry['rel_path'], sha256=entry['sha256'], dimension=3, coord_unit='mm'),
               physics=dict(time_mode='steady', solver='conduction', energy=True),
               materials={'metal':dict(name='material', kind='solid', thermal_conductivity_w_m_k=17.)},
               regions={}, interfaces={}, boundaries={}, metrics={},
               solution=dict(initialization='standard', stages=[dict(iterations=200)]),
               acceptance=dict(energy_balance_abs_tol_w=.01), resources=dict(max_cores=1, max_ram_gb=1.,
                   max_wall_seconds=60, min_free_disk_gb=.01),
               characteristic_length=dict(value=10., unit='mm', origin='CAD', confirmed=True))
    recipe = dict(max_size_m=.002, max_cells=30000, tolerance=.04, min_sicn=.001,
                  volumes={}, selectors={}, remaining_walls={})
    if curved:
        centers = {'east':[.015,0.,0.], 'west':[.005,0.,0.]}
    elif two_ports:
        centers = {'base':[.005,.002625,.004], 'cover':[.005,.008,.004]}
    else:
        centers = {'air':[.005,.002,.004], 'foil':[.005,.006,.004], 'liquid':[.005,.010,.004]}
        raw['physics'].update(solver='pressure-based', turbulence='laminar', operating_pressure_pa=101325.)
        raw['solution']['initialization'] = 'hybrid'
        raw['acceptance']['mass_balance_rel_tol'] = .001
    for role, center in centers.items():
        recipe['volumes'][role] = dict(centroid_m=center)
        fluid = role in ('air','liquid')
        raw['regions'][role] = dict(kind='fluid' if fluid else 'solid', material=role if fluid else 'metal', zone='cells-'+role)
        wall = role+'-shell'
        raw['boundaries'][wall] = dict(kind='wall', zone=wall, region=role, temperature_k=310. if role==next(iter(centers)) else 290.)
        recipe['remaining_walls'][role] = wall
        if fluid:
            raw['materials'][role] = dict(kind='fluid', name=role+'-phase', density_kg_m3=1., viscosity_pa_s=.001,
                                           thermal_conductivity_w_m_k=.1, specific_heat_j_kg_k=900.)
            for side, normal in [('in',-1), ('out',1)]:
                label = role+'-'+side
                port = dict(kind='velocity-inlet', velocity_m_s=.1) if normal<0 else dict(
                    kind='pressure-outlet', gauge_pressure=dict(value=0.,unit='Pa',origin='test', confirmed=True))
                raw['boundaries'][label] = dict(region=role, zone=label, temperature_k=300., **port)
                recipe['selectors'][label] = [dict(normal=[normal,0,0])]
    names = list(centers)
    for i, (a,b) in enumerate(zip(names,names[1:])):
        raw['interfaces'][f'junction{i}'] = dict(kind='thermal-contact', connection='nonconformal', region_a=a,
            region_b=b, zone=f'wall{i}a', shadow_zone=f'wall{i}b', contact_resistance_m2_k_w=.0001)
    if two_ports:
        raw['interfaces']['junction1'] = dict(raw['interfaces']['junction0'], zone='wall1a', shadow_zone='wall1b',
                                               contact_resistance_m2_k_w=.002)
        recipe['interface_selectors'] = {f'junction{i}':[dict(centroid_m=[x,.006,.004])] for i,x in enumerate((.0015,.0085))}
    raw['metrics']['heat'] = dict(scope='interface', role='junction0', field='heat_rate_w', reduction='integral',
                                  absolute_tol=1.e-5, relative_tol=.001)
    (project/'project.json').write_text(json.dumps(raw))
    config = root/'recipe.json'
    config.write_text(json.dumps(recipe))
    return project, config


def check_export(test, path, expected):
    # Independently parse the Fluent face list and integrate signed tetrahedral shell volumes.
    cells, zones, rows = {}, {}, []
    lines = iter(path.read_text().splitlines())
    for line in lines:
        if line.startswith('(10 (1 '):
            points = np.array([list(map(float, s.split())) for s in iter(lines.__next__, '))')])
        elif line.startswith('(12 (') and line.endswith(' ('):
            zid, first, last, kind, _ = (int(v,16) for v in line[5:-3].split())
            cells[zid] = (first, last, kind)
            test.assertEqual(next(lines).split(), ['2']*(last-first+1))
        elif line.startswith('(13 (') and line.endswith(' ('):
            zid, first, last, kind, _ = (int(v,16) for v in line[5:-3].split())
            test.assertEqual(first, len(rows)+1)
            rows.extend([int(v,16) for v in s.split()] for s in iter(lines.__next__, '))'))
            test.assertEqual(last, len(rows))
        elif line.startswith('(45 ('):
            zid, kind, name = line[5:-4].split()
            zones[name] = (int(zid), kind)
    rows = np.array(rows)
    test.assertTrue((rows[:,0]==3).all())
    xyz = points[rows[:,1:4]-1]
    volumes = np.einsum('ij,ij->i',xyz[:,0],np.cross(xyz[:,1],xyz[:,2]))/6
    ids = rows[:,4:]
    n = expected['mesh']['cell_count']
    test.assertEqual(ids.max(), n)
    np.testing.assert_equal(np.bincount(ids.ravel())[1:], 4)
    vol = np.bincount(ids[:,1],weights=volumes,minlength=n+1)-np.bincount(ids[:,0],weights=volumes,minlength=n+1)
    test.assertTrue((vol[1:]>0).all())
    seen = set()
    for region in expected['regions'].values():
        zid, kind = zones[region['zone']]
        first, last, code = cells[zid]
        test.assertEqual(kind,region['kind'])
        test.assertEqual(code,17 if kind=='solid' else 1)
        test.assertAlmostEqual(vol[first:last+1].sum(), region['volume_m3'], delta=1e-16)
        subset = rows[(ids[:,0]>=first)&(ids[:,0]<=last)]
        test.assertTrue(((subset[:,5]==0)|((subset[:,5]>=first)&(subset[:,5]<=last))).all())
        nodes = set(subset[:,1:4].ravel())
        test.assertFalse(seen & nodes)
        seen.update(nodes)


class TetQuality(unittest.TestCase):
    def test_circumsphere_ratio_detects_low_quality_across_chunks(self):
        regular = np.array([[0.,0.,0.], [1.,0.,0.], [.5,np.sqrt(3)/2,0.], [.5,np.sqrt(3)/6,np.sqrt(2/3)]])
        skinny = regular.copy()
        skinny[3,2] = .1
        np.testing.assert_allclose(_equivolume_ratio(np.stack((regular, regular*.01 + 3.))), 1., atol=1e-12)
        points = dict(enumerate(np.vstack((regular,skinny)), 1))
        cells = np.r_[np.tile([1,2,3,4], 16384), [5,6,7,8]]
        with self.assertRaisesRegex(ValueError, 'low_equivolume_ratio'):
            _screen_tetrahedra(points, cells, .1, 'part')
        with self.assertRaisesRegex(ValueError, 'degenerate_tetrahedron'):
            _equivolume_ratio(regular[None, [0,1,2,2]])


@unittest.skipUnless(importlib.util.find_spec('gmsh'), 'optional Gmsh required')
class RegionalMeshing(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_three_bodies_to_registered_solver_preview(self):
        project, cfg = assembly(self.root)
        cfg.write_text(json.dumps(dict(json.loads(cfg.read_bytes()), max_size_m=.0015, optimize_netgen=True)))
        before = sha256_file(project/'inputs/input_manifest.json')
        info = prepare_regional_mesh(project, inspect=True)
        self.assertEqual(len(info['bodies']), 3)
        self.assertEqual(sum(len(f['owners'])==2 for f in info['faces'].values()), 2)
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(['mesh-regional',str(project),'--recipe',str(cfg),'--child','candidate'])
        self.assertEqual(code,0,out.getvalue())
        result = json.loads(out.getvalue())
        child = Path(result['project_dir'])
        self.assertEqual(sha256_file(project/'inputs/input_manifest.json'),before)
        self.assertEqual(verify_inputs_integrity(child)['verdict'],'EVIDENCE-COMPLETE')
        self.assertAlmostEqual(result['regions']['foil']['volume_m3'],3.2e-7,delta=1e-16)
        check_export(self,child/result['mesh']['rel_path'],result)
        run = Path(init_project_run(child,decision='check automatic mesh',run_id='inspect')['run_dir'])
        args = dict(run_dir=str(run))
        request = dict(args, dry_run=True, patch={'solve_spec': True})
        # Keep both checks independent of the developer's live SP0 profile.
        unqualified = OmpMcpServer(allowed_roots=[child], backend=UnavailableFluentBackend())
        unqualified.call_tool('set_workflow_phase', dict(args, layer='solve'))
        with patch('pyfluent_mcp_compat.handlers_solve.DEFAULT_PROFILE', self.root/'missing-profile.json'):
            blocked = unqualified.call_tool('cfd_transaction', request)
        self.assertEqual(blocked['error_code'], 'operation_not_verified', blocked)
        self.assertEqual(blocked['reason'], 'profile_lock_missing', blocked)
        server = OmpMcpServer(allowed_roots=[child], backend_mode='fake')
        server.call_tool('set_workflow_phase', dict(args, layer='solve'))
        preview = server.call_tool('cfd_transaction', request)
        self.assertEqual(preview['status'],'preview',preview)
        self.assertEqual(preview['context']['required_actions'], ['solve', 'qualify'])
        store = RunStore(run)
        self.assertIsNone(store.get_active_grant())
        spec = store.verify_spec_snapshot_integrity()['spec']
        plan = compile_transaction_plan(spec,{'solve_spec':True},registered_source=str(child/result['mesh']['rel_path']))
        self.assertEqual(plan.ops[0].params['mesh_profile'],'cht-solid-fluid')
        self.assertEqual(plan.ops[1].params['faces']['air-in']['owner'],'cells-air')
        with self.assertRaisesRegex(ValueError,'already exists'):
            prepare_regional_mesh(project,recipe_path=cfg,child='candidate')

    def test_curved_exteriors_have_measured_surface_and_volume(self):
        project,cfg = assembly(self.root,curved=True)
        cfg.write_text(json.dumps(dict(json.loads(cfg.read_bytes()), optimize_netgen=True)))
        result = prepare_regional_mesh(project,recipe_path=cfg,child='curved')
        check_export(self,self.root/'curved'/result['mesh']['rel_path'],result)
        self.assertAlmostEqual(result['regions']['east']['volume_m3'], np.pi*.004**2*.01, delta=2.e-8)
        receipt = json.loads((self.root/'curved'/result['receipt']).read_bytes())
        self.assertTrue(any(row['surface']=='Cylinder' and row['mesh_area_m2']>0 for row in receipt['faces'].values()))
        for row in result['regions'].values():
            self.assertGreaterEqual(row['min_equivolume_ratio'], receipt['min_equivolume_ratio_required'])

    def test_two_separate_contact_patches_between_same_bodies(self):
        project,cfg = assembly(self.root,two_ports=True)
        result = prepare_regional_mesh(project,recipe_path=cfg,child='notched')
        lower,upper = (result['regions'][k]['surfaces'] for k in ('base','cover'))
        self.assertNotEqual(lower['wall0a'],lower['wall1a'])
        self.assertEqual(lower['wall0a'],upper['wall0b'])
        self.assertEqual(lower['wall1a'],upper['wall1b'])
        raw = json.loads(cfg.read_bytes())
        raw['interface_selectors']['junction1'] = raw['interface_selectors']['junction0']
        cfg.write_text(json.dumps(raw))
        with self.assertRaisesRegex(ValueError,'duplicate_contact_surface'):
            prepare_regional_mesh(project,recipe_path=cfg,child='duplicate')
        self.assertFalse((self.root/'duplicate').exists())

    def test_overlapping_solids_cannot_be_published(self):
        project,cfg = assembly(self.root,offset=-1.)
        with self.assertRaisesRegex(ValueError,'overlapping_or_split_STEP_solids'):
            prepare_regional_mesh(project,recipe_path=cfg,child='intersecting')
        self.assertFalse((self.root/'intersecting').exists())

    def test_rejects_ambiguous_roles_cell_overrun_and_missing_evidence(self):
        project,cfg = assembly(self.root)
        recipe = json.loads(cfg.read_bytes())
        for issue in ('non_unique_volume','ambiguous_face','cell_budget_exceeded','low_quality_tetrahedra'):
            raw = deepcopy(recipe)
            if issue=='non_unique_volume':
                raw['volumes']['air'] = {'volume_m3':3.2e-7}
            elif issue=='ambiguous_face':
                raw['selectors']['air-in'] = [{'area_m2':3.2e-5}]
            elif issue=='cell_budget_exceeded':
                raw['max_cells'] = 160
            else:
                raw['min_sicn'] = .999
            cfg.write_text(json.dumps(raw))
            with self.subTest(issue=issue), self.assertRaisesRegex(ValueError,issue):
                prepare_regional_mesh(project,recipe_path=cfg,child='refused')
            self.assertFalse((self.root/'refused').exists())
        raw = json.loads((project/'project.json').read_bytes())
        raw['source']['coord_unit'] = 'm'
        (project/'project.json').write_text(json.dumps(raw))
        with self.assertRaisesRegex(ValueError,'STEP audit failed'):
            prepare_regional_mesh(project,inspect=True)
        raw['source']['sha256'] = 'a'*64
        (project/'project.json').write_text(json.dumps(raw))
        with self.assertRaisesRegex(ValueError,'Unregistered STEP'):
            prepare_regional_mesh(project,inspect=True)
