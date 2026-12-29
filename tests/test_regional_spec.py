"""Regional physics must survive freezing without becoming a single-fluid run."""
from copy import deepcopy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

try:
    import jsonschema
except ImportError:  # pragma: no cover - optional dev dependency
    jsonschema = None
import h5py

from omp_fluent_mcp.cli import main
from omp_platform.project import ProjectError, check_project, init_project, init_project_run, register_input_file
from omp_platform.store import RunStore, RunStoreError
from omp_platform.tx import CaseSpecIR, compile_transaction_plan, precheck_transaction, reconcile_post_solve
from omp_platform.tx.case_spec_ir import UnsupportedRoute
from omp_platform.tx.simulation_spec import normalize_project
from omp_platform.tx.regional_setup import regional_contract, setup_issues
from omp_platform.post.regional_balance import thermal_balance, check_face_heat, interface_side_temperatures
from pyfluent_mcp_compat.backends.regional_reports import regional_reports
from omp_platform.jobs.convergence import Convergence
from omp_platform.post.cff_pair import _regional_fields
from omp_platform.post.connectivity import zone_ranges
from omp_platform.verdicts import Verdict
from pyfluent_mcp_compat.backends.regional import _topology
from pyfluent_mcp_compat.server import OmpMcpServer
from tests.test_b5_stages import RecordingControl


def quantity(value, unit):
    return dict(value=value, unit=unit, origin='drawing', confirmed=True)


def conduction():
    return dict(schema_version=3, origin='material data', confirmed=True,
                source=dict(kind='step', rel_path='inputs/geometry/part.step', sha256='a'*64, dimension=3, coord_unit='mm'),
                physics=dict(solver='conduction', time_mode='steady', energy=True),
                materials={'alloy': dict(kind='solid', name='alloy', thermal_conductivity_w_m_k=35)},
                regions={'body': dict(kind='solid', zone='cell-1', material='alloy')},
                boundaries={'sink': dict(kind='wall', region='body', zone='outer', temperature_k=290)},
                sources={'generation': dict(kind='energy', region='body', power_density_w_m3=3000)},
                metrics={'peak': dict(scope='region', role='body', field='temperature_k', reduction='max',
                                      absolute_tol=.2, relative_tol=0)},
                characteristic_length=quantity(25, 'mm'), acceptance=dict(energy_balance_rel_tol=.01),
                resources=dict(max_cores=2, max_ram_gb=4))


def exchanger():
    raw = conduction()
    raw['physics'].update(solver='pressure-based', turbulence='laminar', operating_pressure_pa=101325)
    raw['acceptance']['mass_balance_rel_tol'] = .001
    raw['interfaces'] = {}
    for side, density, temp in [('cold', 999, 280), ('hot', 1.1, 350)]:
        raw['materials'][side] = dict(kind='fluid', name=side, density_kg_m3=density, viscosity_pa_s=.001,
                                      specific_heat_j_kg_k=1000, thermal_conductivity_w_m_k=.2)
        raw['regions'][side] = dict(kind='fluid', material=side, zone=side+'-cells')
        raw['boundaries'][side+'-feed'] = dict(kind='mass-flow-inlet', zone=side+'-in', region=side,
                                              mass_flow_kg_s=.2, temperature_k=temp)
        raw['boundaries'][side+'-exit'] = dict(kind='pressure-outlet', zone=side+'-out', region=side,
                                              gauge_pressure=quantity(-1, 'kPa'), temperature_k=temp)
        raw['interfaces'][side] = dict(kind='thermal-contact', region_a=side, region_b='body', zone=side+'-wall',
                                       shadow_zone=side+'-shadow', contact_resistance_m2_k_w=0)
    raw['metrics']['drop'] = dict(scope='boundary', role='hot-feed', reference_role='hot-exit', field='pressure_pa',
                                  reduction='area_average', absolute_tol=1, relative_tol=.01)
    raw['metrics']['duty'] = dict(scope='interface', role='cold', field='heat_rate_w', reduction='integral',
                                  absolute_tol=.1, relative_tol=.01)
    return raw


def executable(raw):
    raw['execution'] = 'regional_setup'
    raw['source'].update(kind='mesh', coord_unit='m', rel_path='inputs/geometry/assembly.msh')
    raw['resources'].update(max_wall_seconds=120, min_free_disk_gb=1.)
    return raw


class RegionalSetup(unittest.TestCase):
    def test_multiple_circuits_do_not_share_properties_or_duplicate_sources(self):
        raw = executable(exchanger())
        raw['sources']['cooling'] = dict(kind='energy', region='body', power_density_w_m3=-200.)
        raw['regions']['body']['zone'] = 'renamed-metal'
        spec, physical = normalize_project(raw)
        del raw['execution']
        self.assertEqual(physical, normalize_project(raw)[1])
        patch = {'regional_setup': True}
        plan = compile_transaction_plan(spec, patch, registered_source='grid.msh')
        cfg = plan.ops[1].params
        self.assertEqual(cfg['cells']['renamed-metal']['power_density_w_m3'], 2800.)
        self.assertIsNone(cfg['cells']['hot-cells']['power_density_w_m3'])
        self.assertEqual(cfg['interfaces']['cold-wall']['neighbour'], 'renamed-metal')
        self.assertEqual(cfg['faces']['cold-in']['owner'], 'cold-cells')
        self.assertEqual(cfg['faces']['hot-out']['gauge_pressure_pa'], -1000.)
        self.assertEqual(cfg['materials'][cfg['cells']['hot-cells']['material']]['density_kg_m3'], 1.1)
        self.assertNotIn('final_verified', plan.expected_readback)
        for other in ({'solve_spec': True}, {'regional_setup': 1}, {'regional_setup': True, 'iterations': 1}, {'load_source': True}):
            with self.subTest(patch=other), self.assertRaises(UnsupportedRoute):
                compile_transaction_plan(spec, other, registered_source='grid.msh')
        with self.assertRaises(UnsupportedRoute):
            compile_transaction_plan(spec, patch, registered_source='grid.msh', boundary_areas={'outer': 1.})

    def test_unsupported_physics_is_not_silently_dropped(self):
        raw = executable(exchanger())
        raw['interfaces']['hot']['contact_resistance_m2_k_w'] = .002
        raw['interfaces']['cold']['connection'] = 'nonconformal'
        raw['sources']['push'] = dict(kind='momentum', region='cold', force_density_n_m3=[1, 2, 3])
        spec, _ = normalize_project(raw)
        spec['materials']['hot']['viscosity_pa_s'] = dict(model='polynomial', coefficients=[1e-3, 1e-6])
        patch = {'regional_setup': True}
        report = precheck_transaction(spec, patch)
        self.assertEqual(report['overall_verdict'], 'BLOCKED')
        self.assertEqual({i['code'] for i in report['repairs']},
                         {'unsupported_property_law', 'unsupported_source'})

    def test_piecewise_linear_material_compiles_and_applies_with_readback(self):
        from pyfluent_mcp_compat.backends.regional import _settings

        raw = executable(exchanger())
        raw['materials']['hot']['viscosity_pa_s'] = dict(model='piecewise-linear', data=[[250, .001], [400, .002]])
        spec, _ = normalize_project(raw)
        patch = {'regional_setup': True}
        report = precheck_transaction(spec, patch)
        self.assertEqual(report['overall_verdict'], 'EVIDENCE-COMPLETE', report)
        plan = compile_transaction_plan(spec, patch, registered_source='grid.msh')
        self.assertEqual(
            plan.ops[1].params['materials']['hot']['viscosity_pa_s'],
            {'model': 'piecewise-linear', 'data': [[250.0, 0.001], [400.0, 0.002]]},
        )

        # Verify backend piecewise-linear write + readback against a minimal fake node tree
        class _Node:
            def __init__(self, val=None, allowed=None):
                self._v = val
                self._allowed = allowed

            def get_state(self):
                return self._v

            def set_state(self, v):
                self._v = v

            def allowed_values(self):
                return list(self._allowed) if self._allowed is not None else []

        class _Prop:
            def __init__(self):
                self.option = _Node('constant', ['constant', 'piecewise-linear'])
                self.value = _Node(1.0)
                self.piecewise_linear = type('PWL', (), {'data_points': _Node([])})()

        class _Mat:
            def __init__(self):
                self.density = _Prop()
                self.viscosity = _Prop()
                self.thermal_conductivity = _Prop()
                self.specific_heat = _Prop()

        class _Group(dict):
            def get_object_names(self):
                return list(self.keys())

            def create(self, name):
                self[name] = _Mat()

        class _Cell:
            def __init__(self):
                self.general = type('G', (), {'material': _Node('solid-a')})()
                self.sources = type('S', (), {'enable': _Node(False), 'terms': _Group()})()

        class _Setup:
            def __init__(self):
                self.general = type('G', (), {'solver': type('S', (), {'time': _Node('steady')})()})()
                self.models = type('M', (), {'energy': type('E', (), {'enabled': _Node(True)})()})()
                self.materials = type('Mat', (), {'solid': _Group(), 'fluid': _Group()})()
                self.cell_zone_conditions = type('CZ', (), {'fluid': _Group(), 'solid': _Group({'solid-zone': _Cell()})})()
                self.boundary_conditions = type('BC', (), {'wall': _Group()})()

        class _Session:
            def __init__(self):
                self.settings = type('Set', (), {
                    'setup': _Setup(),
                    'solution': type('Sol', (), {'controls': type('C', (), {'equations': _Node({'temperature': True})})()})(),
                })()

        sess = _Session()
        settings = {
            'physics': {'solver': 'conduction', 'energy': True},
            'materials': {
                'core': {
                    'kind': 'solid',
                    'name': 'solid-a',
                    'thermal_conductivity_w_m_k': {'model': 'piecewise-linear', 'data': [[250.0, 10.0], [400.0, 20.0]]},
                }
            },
            'cells': {'solid-zone': {'kind': 'solid', 'material': 'solid-a', 'power_density_w_m3': None}},
            'faces': {},
            'interfaces': {},
        }
        obs_w = _settings(sess, settings, 3, RecordingControl(), write=True)
        self.assertEqual(obs_w['materials.core.thermal_conductivity_w_m_k.option'], 'piecewise-linear')
        self.assertEqual(obs_w['materials.core.thermal_conductivity_w_m_k'], [[250.0, 10.0], [400.0, 20.0]])
        obs_r = _settings(sess, settings, 3, None, write=False)
        self.assertEqual(obs_r['materials.core.thermal_conductivity_w_m_k'], [[250.0, 10.0], [400.0, 20.0]])
        sess.settings.setup.materials.solid['solid-a'].thermal_conductivity.piecewise_linear.data_points.set_state(
            [{'item': 250.0, 'value': 10.0}, {'item': 400.0, 'value': 99.0}]
        )
        with self.assertRaisesRegex(ValueError, 'piecewise-linear readback mismatch'):
            _settings(sess, settings, 3, None, write=False)

    def test_nonconformal_contact_and_resistance_precheck_boundaries(self):
        raw = executable(exchanger())
        raw.update(execution='regional_solve', solution=dict(initialization='standard', stages=[dict(iterations=100)]))
        raw['acceptance'].update(energy_balance_abs_tol_w=.01)
        raw['acceptance'].pop('energy_balance_rel_tol')
        raw['interfaces']['cold']['connection'] = 'nonconformal'
        raw['interfaces']['cold']['contact_resistance_m2_k_w'] = .002
        raw['interfaces']['hot']['contact_resistance_m2_k_w'] = .001
        raw['metrics']['a_temp'] = dict(scope='interface', role='cold', field='temperature_k', side='a',
                                        reduction='area_average', absolute_tol=.2, relative_tol=0)
        spec, _ = normalize_project(raw)
        report = precheck_transaction(spec, {'solve_spec': True})
        self.assertEqual(report['overall_verdict'], 'BLOCKED')
        self.assertEqual({i['code'] for i in report['repairs']}, {'nonconformal_interface_temp_monitor_unsupported'})
        del raw['metrics']['a_temp']
        spec, _ = normalize_project(raw)
        plan = compile_transaction_plan(spec, {'solve_spec': True}, registered_source='grid.msh')
        cold = plan.ops[1].params['interfaces']['cold-wall']
        self.assertEqual((cold['connection'], cold['resistance_m2_k_w'], cold['role']),
                         ('nonconformal', .002, 'cold'))
        self.assertEqual(plan.ops[1].params['interfaces']['hot-wall']['resistance_m2_k_w'], .001)
        conduction_only = deepcopy(spec)
        conduction_only['physics']['solver'] = 'conduction'
        conduction_only['interfaces'] = {'bond': dict(kind='thermal-contact', region_a='body', region_b='coat',
            contact_resistance_m2_k_w=.01)}
        conduction_only['interface_bindings'] = {'bond': dict(zone='one', shadow_zone='two', connection='nonconformal')}
        conduction_only['regions'] = {'body': dict(kind='solid'), 'coat': dict(kind='solid')}
        conduction_only['metrics'] = {'flow_like': dict(scope='region', role='body', field='speed_m_s', reduction='max')}
        codes = {i['code'] for i in setup_issues(conduction_only)}
        self.assertIn('unsupported_conduction_metric', codes)
        cont = deepcopy(spec)
        cont['interfaces'] = {'loop': dict(kind='fluid-continuity', region_a='cold', region_b='hot')}
        cont['interface_bindings'] = {'loop': dict(zone='z1', shadow_zone='z2', connection='nonconformal')}
        self.assertIn('nonconformal_continuity_unverified', {i['code'] for i in setup_issues(cont)})

    def test_interface_side_temperatures_are_area_weighted_on_resolved_walls(self):
        with tempfile.TemporaryDirectory() as tmp:
            case, data = Path(tmp)/'case.cas.h5', Path(tmp)/'case.dat.h5'
            with h5py.File(case, 'w') as f:
                mesh = f.create_group('meshes/1')
                mesh.attrs.update(faceCount=4, cellCount=2, dimension=2)
                t = mesh.create_group('faces/zoneTopology')
                t['name'] = [b'wall_a;wall_b']
                cells = mesh.create_group('cells/zoneTopology')
                cells['name'], cells['id'] = [b'cell_a;cell_b'], [7, 9]
                t['id'], t['zoneType'], t['c0'], t['shadowZoneId'] = [11, 12], [3, 3], [7, 9], [12, 11]
                t['minId'], t['maxId'], t['c1'] = [1, 3], [2, 4], [0, 0]
                ng = mesh.create_group('faces/nodes').create_group('1')
                ng['nnodes'] = [2, 2, 2, 2]
                ng['nodes'] = [1, 2, 2, 3, 4, 5, 5, 6]
                ng.attrs.update(minId=1, maxId=4)
                coords = mesh.create_group('nodes/coords')
                ds = coords.create_dataset('1', data=[[0., 0.], [0., 1.], [0., 4.], [1., 0.], [1., 2.], [1., 4.]])
                ds.attrs.update(minId=1, maxId=6)
            with h5py.File(data, 'w') as f:
                faces = f.create_group('results/1/phase-1/faces')
                q = faces.create_group('SV_HEAT_FLUX').create_dataset('1', data=[-1., -3., 2., 2.])
                q.attrs.update(minId=1, maxId=4)
                s = faces.create_group('SV_T').create_dataset('1', data=[300., 302., 310., 310.])
                s.attrs.update(minId=1, maxId=4)
            cfg = dict(interface_bindings={'bond': dict(zone='wall_a', shadow_zone='wall_b', connection='conformal')},
                       region_bindings={'first': 'cell_a', 'second': 'cell_b'},
                       interfaces={'bond': dict(kind='thermal-contact', region_a='first', region_b='second')},
                       interface_walls={'bond': dict(a='wall_a', b='wall_b', area_m2=4.)})
            sample = dict(boundaries={}, interfaces={'bond': dict(a=-4., b=4.)})
            with h5py.File(case) as f:
                spans = zone_ranges(f['meshes/1'])
            self.assertEqual(check_face_heat(spans, data, cfg, sample), {'wall_a': -4., 'wall_b': 4.})
            def read_temperatures(contract):
                with h5py.File(case) as f:
                    return interface_side_temperatures(f['meshes/1'], spans, data, contract)
            row = read_temperatures(cfg)['bond']
            self.assertAlmostEqual(row['side_a_k'], 301.5)
            self.assertAlmostEqual(row['side_b_k'], 310.)
            self.assertAlmostEqual(row['jump_a_minus_b_k'], -8.5)
            self.assertAlmostEqual(row['area_a_m2'], 4.)
            for bad in ({}, {'bond': dict(a='wall_b', b='wall_a')}, {'bond': dict(a='wall_a', b='wall_b', area_m2=3.)}):
                with self.subTest(walls=bad), self.assertRaisesRegex(ValueError, 'contact|area_mismatch'):
                    read_temperatures(dict(cfg, interface_walls=bad))
            with h5py.File(case, 'r+') as f:
                f['meshes/1/faces/zoneTopology/c0'][:] = [9, 7]
            with self.assertRaisesRegex(ValueError, 'regional_contact_mismatch'):
                read_temperatures(cfg)
            sample['interfaces']['bond']['a'] = -3.
            with self.assertRaisesRegex(ValueError, 'face_heat_mismatch'):
                check_face_heat(spans, data, cfg, sample)

    def test_face_areas_support_pure_nci_zone_query(self):
        from omp_platform.post.connectivity import zone_face_areas
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'nci.cas.h5'
            with h5py.File(path, 'w') as f:
                mesh = f.create_group('meshes/1')
                mesh.attrs.update(faceCount=3, cellCount=2, dimension=2)
                t = mesh.create_group('faces/zoneTopology')
                t['name'] = [b'nci_pair;outer']
                t['minId'], t['maxId'], t['c1'] = [1, 3], [2, 3], [2, 0]
                ng = mesh.create_group('faces/nodes').create_group('1')
                ng['nnodes'] = [0, 0, 2]
                ng['nodes'] = [1, 3]
                ng.attrs.update(minId=1, maxId=3)
                it = mesh.create_group('faces/interface')
                it['nciTopology'] = [[7, 1, 2, 0, 0]]
                zg = it.create_group('7')
                zg['area'] = [[0., -0.5], [0., -1.5]]
                cds = mesh.create_group('nodes/coords').create_dataset('1', data=[[0., 0.], [1., 0.], [0., 1.]])
                cds.attrs.update(minId=1, maxId=3)
            with h5py.File(path) as f:
                only = zone_face_areas(f['meshes/1'], ['nci_pair'])
                both = zone_face_areas(f['meshes/1'], ['nci_pair', 'outer'])
            self.assertAlmostEqual(float(only['nci_pair'].sum()), 2.0)
            self.assertEqual(len(only['nci_pair']), 2)
            self.assertAlmostEqual(float(both['outer'][0]), 1.0)

    def test_regional_reports_use_native_without_sources_for_multiple_sources(self):
        class Leaf:
            def __init__(self, rec, key):
                self.rec, self.key = rec, key
            def get_state(self):
                return self.rec.get(self.key)
            def set_state(self, value):
                self.rec[self.key] = value
        class TypeLeaf:
            def __init__(self, rec):
                self.rec = rec
            def allowed_values(self):
                return ['flux-heattransfer', 'volume-zonevol', 'volume-min', 'volume-max', 'volume-average']
            def get_state(self):
                return self.rec['kind']
            def set_state(self, value):
                self.rec['kind'] = value
        class Collection:
            def __init__(self, meta):
                self.meta, self.nodes = meta, {}
            def get_object_names(self):
                return list(self.nodes)
            def create(self, name):
                rec = {'kind': None, 'field': None}
                self.meta[name] = rec
                node = type('Node', (), {})()
                node.report_type = TypeLeaf(rec)
                node.field = Leaf(rec, 'field')
                for attr in ('cell_zones', 'surface_names', 'boundaries'):
                    setattr(node, attr, Leaf(rec, attr))
                self.nodes[name] = node
                return node
            def __delitem__(self, name):
                del self.nodes[name]
        class Reports:
            def __init__(self):
                self.meta = {}
                for g in ('volume', 'surface', 'flux'):
                    setattr(self, g, Collection(self.meta))
            def compute(self, report_defs):
                row = {}
                for name in report_defs:
                    rec = self.meta[name]
                    if rec['kind'] == 'volume-zonevol':
                        row[name] = [.002]
                    elif rec['kind'] == 'flux-heattransfer':
                        # Net includes 7 W of local source; without-sources is the true -3 W face flux.
                        row[name] = [4.]
                        if self.bare is not None:
                            row[name + '(without-sources)'] = self.bare
                    else:
                        row[name] = [300.]
                return [row]
        reports = Reports()
        reports.bare = [-3.]
        session = type('S', (), {})()
        session.settings = type('St', (), {'solution': type('Sol', (), {'report_definitions': reports})()})()
        contract = dict(regions={'r': {'kind': 'solid'}}, region_bindings={'r': 'cells'},
                        boundaries={}, interfaces={'bond': {'kind': 'thermal-contact'}},
                        interface_bindings={'bond': {'zone': 'src', 'shadow_zone': 'src_s'}},
                        metrics={}, sources={'s1': {'region': 'r', 'power_density_w_m3': 100}},
                        interface_walls={'bond': {'a': 'wall_a', 'b': 'wall_b'}})
        guard = RecordingControl()
        with regional_reports(session, contract, guard=guard) as sample:
            out = sample()
        self.assertEqual(out['interfaces']['bond'], {'a': -3., 'b': -3.})
        for missing, error in [(None, 'missing_without_sources'), ([], 'missing_regional_report'),
                               ([None], 'missing_regional_report'), ([float('nan')], 'nan_or_inf')]:
            reports.bare = missing
            with self.subTest(missing=missing), regional_reports(session, contract, guard=guard) as sample:
                with self.assertRaisesRegex(ValueError, error):
                    sample()
        reports.bare = None
        with regional_reports(session, dict(contract, sources={}), guard=guard) as sample:
            self.assertEqual(sample()['interfaces']['bond'], {'a': 4., 'b': 4.})

    def test_wrong_owner_or_asymmetric_shadow_is_not_a_contact(self):
        raw = executable(conduction())
        raw['regions']['coat'] = dict(kind='solid', material='alloy', zone='cell-2')
        raw['interfaces'] = dict(joint=dict(kind='thermal-contact', region_a='body', region_b='coat',
            zone='one', shadow_zone='two', contact_resistance_m2_k_w=0))
        spec, _ = normalize_project(raw)
        settings = compile_transaction_plan(spec, {'regional_setup': True}, registered_source='x').ops[1].params
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'test.cas.h5'
            with h5py.File(path, 'w') as f:
                mesh = f.create_group('meshes/1')
                mesh.attrs.update(cellCount=2, faceCount=3, dimension=3)
                for kind, names, rows in [('cells', b'cell-1;cell-2', dict(id=[7,9], zoneType=[17,17])),
                        ('faces', b'outer;one;two', dict(id=[11,12,13], zoneType=[3,3,3], c0=[7,7,9],
                        c1=[0,9,7], shadowZoneId=[0,13,12]))]:
                    topo = mesh.create_group(kind+'/zoneTopology')
                    topo['name'] = [names]
                    topo['minId'] = topo['maxId'] = list(range(1, len(rows['id'])+1))
                    for key, values in rows.items():
                        topo[key] = values
                nodes = mesh.create_group('faces/nodes/1')
                nodes.attrs.update(minId=1, maxId=3)
                nodes['nnodes'] = [3, 3, 3]
                nodes['nodes'] = [1, 2, 3, 1, 2, 3, 3, 2, 1]
                mesh['nodes/coords/1'] = [[0., 0., 0.], [1., 0., 0.], [0., 1., 0.]]
            topology, walls, _ = _topology(path, spec['source'], settings)
            self.assertEqual(topology['cell_count'], 2)
            self.assertEqual(walls['joint']['area_m2'], .5)
            for key, values, error in [('shadowZoneId', [0,13,0], 'contact'), ('c0', [9,7,9], 'boundary')]:
                with h5py.File(path, 'r+') as f:
                    f['meshes/1/faces/zoneTopology/'+key][:] = values
                with self.assertRaisesRegex(ValueError, error):
                    _topology(path, spec['source'], settings)


class RegionalSolve(unittest.TestCase):
    def setUp(self):
        raw = executable(exchanger())
        raw.update(execution='regional_solve', solution=dict(initialization='hybrid', stages=[dict(iterations=200)]))
        raw['acceptance'].update(energy_balance_abs_tol_w=.01, energy_reference_w=10.)
        raw['sources']['loss'] = dict(kind='energy', region='body', power_density_w_m3=-1000.)
        self.raw = raw
        self.spec, _ = normalize_project(raw)
        self.contract = regional_contract(self.spec)
        self.sample = dict(regions={r: dict(volume_m3=.002, min_k=290., max_k=310., volume_average_k=300.)
                                    for r in raw['regions']},
                           boundaries={'outer': dict(heat_rate_w=-4.)},
                           interfaces={'cold': dict(a=2., b=-2.), 'hot': dict(a=-2., b=2.)},
                           metrics=dict(peak=310., drop=5., duty=-2.))
        for role, sign in [('hot', 1), ('cold', -1)]:
            self.sample['boundaries'][role+'-in'] = dict(mass_flow_kg_s=.2, heat_rate_w=sign, temperature_k=300.)
            self.sample['boundaries'][role+'-out'] = dict(mass_flow_kg_s=-.2, heat_rate_w=sign, temperature_k=300.)

    def test_opposite_errors_do_not_cancel_in_independent_circuits(self):
        result = thermal_balance(self.contract, self.sample)
        self.assertEqual(result['source_power_w']['body'], 4.)
        self.assertEqual(result['overall_verdict'], 'EVIDENCE-COMPLETE')
        self.sample['boundaries']['cold-out']['heat_rate_w'] -= .5
        self.sample['boundaries']['hot-out']['heat_rate_w'] += .5
        self.sample['boundaries']['cold-out']['mass_flow_kg_s'] -= .01
        self.sample['boundaries']['hot-out']['mass_flow_kg_s'] += .01
        result = thermal_balance(self.contract, self.sample)
        self.assertEqual(result['global_net_w'], 0.)
        self.assertEqual(result['overall_verdict'], 'FAIL')
        self.assertAlmostEqual(result['metrics']['mass:cold'], .05)
        self.assertEqual(result['metrics']['region:hot:abs_w'], .5)
        self.assertEqual(result['metrics']['region:hot:relative'], .05)

    def test_balanced_flux_cannot_hide_a_wrong_contact_law(self):
        self.raw['interfaces']['cold']['contact_resistance_m2_k_w'] = .25
        self.raw['acceptance'].update(contact_jump_abs_tol_k=.01, contact_jump_rel_tol=.02)
        spec, _ = normalize_project(self.raw)
        contract = regional_contract(spec)
        readings = {'cold': dict(area_a_m2=.25, jump_a_minus_b_k=-2.03),
                    'hot': dict(area_a_m2=1., jump_a_minus_b_k=.009)}
        result = thermal_balance(contract, self.sample, contact_temperatures=readings)
        self.assertEqual(result['overall_verdict'], 'EVIDENCE-COMPLETE')
        self.assertEqual(result['interfaces']['cold']['predicted_jump_k'], -2.)
        self.assertEqual(result['interfaces']['cold']['jump_limit_source'], 'frozen')
        for role, bad in [('cold', 2.), ('cold', -2.05), ('hot', .011)]:
            with self.subTest(role=role, jump=bad):
                wrong = deepcopy(readings)
                wrong[role]['jump_a_minus_b_k'] = bad
                audit = thermal_balance(contract, self.sample, contact_temperatures=wrong)
                self.assertEqual(audit['global_net_w'], 0.)
                self.assertEqual(audit['overall_verdict'], 'FAIL')
                self.assertEqual([r['metric'] for r in audit['matrix'] if r['verdict'] == 'FAIL'],
                                 [f'interface:{role}:jump_error_k'])
        with self.assertRaisesRegex(ValueError, 'incomplete_contact_temperatures'):
            thermal_balance(contract, self.sample, contact_temperatures={'hot': readings['hot']})
        self.raw['acceptance']['contact_jump_abs_tol_k'] = -1.
        with self.assertRaisesRegex(ValueError, 'contact_jump_abs_tol_k'):
            normalize_project(self.raw)

    def test_interface_balance_is_independent_and_required_by_window(self):
        controller = Convergence.from_spec(self.spec, 0)
        residuals = dict.fromkeys(controller.policy['residual_limits'], 1e-9)
        self.sample['interfaces']['cold']['b'] -= .2
        self.sample['interfaces']['hot']['b'] += .2
        for step in range(10, 101, 10):
            row = controller.sample(residuals, self.sample, .1, iteration=step)
        self.assertEqual(row['decision'], 'continue')
        self.assertAlmostEqual(row['metrics']['region:body:abs_w'], 0.)
        self.assertIn('interface:hot:abs_w', row['balance_failures'])
        self.sample['interfaces']['cold']['b'] = -2.
        self.sample['interfaces']['hot']['b'] = 2.
        for step in (110, 120, 130):
            row = controller.sample(residuals, self.sample, .1, iteration=step)
        self.assertEqual(row['decision'], 'converged')
        self.sample['interfaces']['cold']['a'] = float('nan')
        with self.assertRaisesRegex(ValueError, 'invalid_regional_measurement'):
            thermal_balance(self.contract, self.sample)

    def test_conduction_has_no_synthetic_flow(self):
        raw = executable(conduction())
        raw.update(execution='regional_solve', solution=dict(initialization='standard', stages=[dict(iterations=100)]))
        raw['acceptance'] = dict(energy_balance_abs_tol_w=.01)
        spec, _ = normalize_project(raw)
        plan = compile_transaction_plan(spec, {'solve_spec': True}, registered_source='fixture.msh')
        self.assertEqual(plan.ops[-2].params['monitor']['residual_limits'], {'energy': 1e-6})
        sample = dict(regions={'body': self.sample['regions']['body']}, boundaries={'outer': {'heat_rate_w': -6.}},
                      interfaces={}, metrics={'peak': 310.})
        result = thermal_balance(regional_contract(spec), sample)
        self.assertEqual(result['overall_verdict'], 'EVIDENCE-COMPLETE')
        self.assertNotIn('mass_balance_rel_err', result['metrics'])
        sample['regions']['body']['volume_m3'] = 0
        with self.assertRaisesRegex(ValueError, 'volume'):
            thermal_balance(regional_contract(spec), sample)

    def test_only_monitored_frozen_thermal_schedule_can_execute(self):
        for override in (dict(initialization='resume'), dict(stages=[dict(iterations=100, monitor=None)]),
                         dict(stages=[dict(iterations=100, equations={'temperature': False})])):
            with self.subTest(override=override), self.assertRaises(ValueError):
                normalize_project(dict(self.raw, solution=dict(self.raw['solution'], **override)))
        with self.assertRaises(UnsupportedRoute):
            compile_transaction_plan(self.spec, {'regional_setup': True}, registered_source='grid')
        del self.raw['acceptance']['energy_reference_w']
        spec, _ = normalize_project(self.raw)
        with self.assertRaisesRegex(UnsupportedRoute, 'energy_reference_w'):
            compile_transaction_plan(spec, {'solve_spec': True}, registered_source='grid')

    def test_interleaved_solid_fluid_cell_spans_and_partial_fields(self):
        with tempfile.TemporaryDirectory() as tmp, h5py.File(Path(tmp)/'data.h5','w') as h:
            mesh = h.create_group('mesh')
            topo = mesh.create_group('cells/zoneTopology')
            topo['name'] = [b'hot-cells;cell-1;cold-cells']
            topo['minId'] = [4,2,1]
            topo['maxId'] = [4,3,1]
            cells = h.create_group('cells')
            cells.create_dataset('SV_T/1', data=[315., 317.]).attrs.update(minId=3,maxId=4)
            cells.create_dataset('SV_T/2', data=[298., 307.]).attrs.update(minId=1,maxId=2)
            for field in ('SV_U','SV_V','SV_W','SV_P'):
                for i in (1,4):
                    cells.create_dataset(f'{field}/{i}', data=[.4]).attrs.update(minId=i,maxId=i)
            pair = _regional_fields(mesh, cells, self.spec, 4, 3)
            self.assertEqual(pair['regions']['body']['max_k'], 315.)
            self.assertEqual(pair['regions']['hot']['min_k'], 317.)
            del cells['SV_P/4']
            with self.assertRaisesRegex(ValueError, 'missing_fluid_cells'):
                _regional_fields(mesh, cells, self.spec, 4, 3)

    def test_heat_flux_replay_requires_both_independent_faces(self):
        with tempfile.TemporaryDirectory() as tmp:
            case, data = Path(tmp)/'mesh.h5', Path(tmp)/'data.h5'
            with h5py.File(case, 'w') as f:
                mesh = f.create_group('meshes/1')
                mesh.attrs['faceCount'] = 4
                topo = mesh.create_group('faces/zoneTopology')
                topo['name'] = [b'right;left']
                topo['minId'], topo['maxId'], topo['c1'] = [3,1], [4,2], [2,1]
            with h5py.File(data, 'w') as f:
                group = f.create_group('results/1/phase-1/faces/SV_HEAT_FLUX')
                group.create_dataset('1', data=[1.,2.]).attrs.update(minId=3,maxId=4)
                group.create_dataset('2', data=[-2.,-1.]).attrs.update(minId=1,maxId=2)
            cfg = dict(interface_bindings={'contact': dict(zone='left',shadow_zone='right')})
            sample = dict(boundaries={}, interfaces={'contact': dict(a=-3., b=3.)})
            with h5py.File(case) as f:
                spans = zone_ranges(f['meshes/1'])
            self.assertEqual(check_face_heat(spans, data, cfg, sample), {'left': -3., 'right': 3.})
            sample['interfaces']['contact']['a'] = -1.4
            with self.assertRaisesRegex(ValueError, 'face_heat_mismatch'):
                check_face_heat(spans, data, cfg, sample)


class RegionalPhysics(unittest.TestCase):
    def test_solid_stack_without_artificial_flow(self):
        raw = conduction()
        raw['regions']['coating'] = dict(kind='solid', zone='cell-2', material='alloy')
        raw['interfaces'] = dict(join=dict(kind='thermal-contact', region_a='body', region_b='coating',
                                           zone='join', contact_resistance_m2_k_w=.0003))
        raw['boundaries']['air'] = dict(kind='wall', zone='free', region='coating',
                                        heat_transfer_coefficient_w_m2_k=12, ambient_temperature_k=300)
        spec, _ = normalize_project(raw)
        self.assertNotIn('fluid', spec)
        self.assertFalse(spec['regime']['turbulent'])
        self.assertEqual(spec['interfaces']['join']['contact_resistance_m2_k_w'], .0003)
        self.assertNotIn('mass_balance_rel_tol', spec['tolerances'])
        self.assertEqual(spec['boundaries']['air']['ambient_temperature_k'], 300)

    def test_steady_solid_temperature_reference_is_component_local(self):
        raw = conduction()
        raw['regions']['cap'] = dict(kind='solid', zone='cap', material='alloy')
        raw['boundaries']['insulated'] = dict(kind='wall', region='cap', zone='skin', heat_flux_w_m2=0)
        with self.assertRaisesRegex(ValueError, 'regions.cap.*temperature or convection'):
            normalize_project(raw)
        raw['interfaces'] = dict(join=dict(kind='thermal-contact', zone='joint', region_a='body',
                                           region_b='cap', contact_resistance_m2_k_w=.01))
        self.assertEqual(normalize_project(raw)[0]['boundaries']['sink']['temperature_k'], 290)
        sink = raw['boundaries']['sink']
        del sink['temperature_k']
        sink['heat_flux_w_m2'] = -200
        with self.assertRaisesRegex(ValueError, 'steady solid component'):
            normalize_project(raw)
        del sink['heat_flux_w_m2']
        sink.update(ambient_temperature_k=300, heat_transfer_coefficient_w_m2_k=10)
        self.assertEqual(normalize_project(raw)[0]['boundaries']['sink']['ambient_temperature_k'], 300)

    def test_isothermal_connected_fluid_regions(self):
        raw = exchanger()
        for key in ('materials', 'regions'):
            raw[key].pop('alloy' if key == 'materials' else 'body')
        raw['materials'].pop('hot')
        raw['regions']['hot']['material'] = 'cold'
        raw['physics'].update(energy=False, turbulence='sst-k-omega')
        raw['acceptance'].pop('energy_balance_rel_tol')
        raw['boundaries'].pop('sink')
        for bc in raw['boundaries'].values():
            bc.pop('temperature_k')
            bc.update(turbulence_intensity=.05, viscosity_ratio=10)
        raw['interfaces'] = dict(link=dict(kind='fluid-continuity', region_a='hot', region_b='cold', zone='link'))
        raw['sources'] = dict(force=dict(kind='momentum', region='hot', force_density_n_m3=[-1, 0, 0]))
        raw['metrics'] = dict(flow=dict(scope='interface', role='link', field='mass_flow_kg_s', reduction='integral',
                                        absolute_tol=.001, relative_tol=0))
        spec, _ = normalize_project(raw)
        self.assertTrue(spec['regime']['turbulent'])
        self.assertEqual(spec['sources']['force']['force_density_n_m3'], [-1, 0, 0])
        raw['sources']['heat'] = conduction()['sources']['generation'] | {'region': 'hot'}
        with self.assertRaisesRegex(ValueError, 'requires energy'):
            normalize_project(raw)

    def test_planar_coupling_and_equivalent_intent(self):
        raw = exchanger()
        raw['source'].update(kind='mesh', rel_path='inputs/geometry/sheet.msh', dimension=2, planar_depth=quantity(2, 'mm'))
        raw['sources']['drive'] = dict(kind='momentum', region='hot', force_density_n_m3=[0, -100])
        spec, physics = normalize_project(raw)
        self.assertEqual(spec['source']['planar_depth_m'], .002)
        self.assertEqual(spec['boundaries']['cold-exit']['gauge_pressure_pa'], -1000)
        self.assertEqual(spec['interface_bindings']['cold']['shadow_zone'], 'cold-shadow')
        self.assertEqual(spec['metrics']['drop']['reference_role'], 'hot-exit')
        raw['source']['planar_depth'] = quantity(.002, 'm')
        raw['boundaries']['cold-exit'].update(gauge_pressure=quantity(-1000, 'Pa'), zone='return-2')
        raw['regions']['body']['zone'] = 'cell-8'
        raw['interfaces']['cold']['shadow_zone'] = 'renamed'
        self.assertEqual(normalize_project(raw)[1], physics)
        raw['source']['planar_depth'] = quantity(.003, 'm')
        self.assertNotEqual(normalize_project(raw)[1], physics)
        raw['sources']['drive']['force_density_n_m3'].append(1)
        with self.assertRaisesRegex(ValueError, 'spatial dimension'):
            normalize_project(raw)

    def test_mesh_pairing_is_not_contact_physics(self):
        raw = exchanger()
        _, physical = normalize_project(raw)
        face = raw['interfaces']['cold']
        face['connection'] = 'nonconformal'
        spec, changed = normalize_project(raw)
        self.assertEqual(changed, physical)
        self.assertEqual(spec['interface_bindings']['cold']['connection'], 'nonconformal')
        face['contact_resistance_m2_k_w'] = .001
        sensor = raw['metrics']['duty']
        sensor.update(field='temperature_k', reduction='area_average')
        with self.assertRaisesRegex(ValueError, 'side'):
            normalize_project(raw)
        sensor['side'] = 'a'
        a = normalize_project(raw)[1]
        sensor['side'] = 'b'
        self.assertNotEqual(a, normalize_project(raw)[1])
        del face['shadow_zone']
        with self.assertRaisesRegex(ValueError, 'shadow_zone'):
            normalize_project(raw)

    def test_material_curves_are_validated_in_the_bound_region(self):
        raw = exchanger()
        table = dict(model='piecewise-linear', data=[[275, .002], [300, .001]])
        raw['materials']['cold']['viscosity_pa_s'] = table
        spec, physics = normalize_project(raw)
        self.assertEqual(spec['materials']['cold']['viscosity_pa_s']['data'][0][0], 275.)
        table['data'][1][1] = .0009
        self.assertNotEqual(physics, normalize_project(raw)[1])
        for rows in ([[275, 1]], [[275, 1], [275, 2]], [[300, 1], [270, 2]],
                     [[275, 0], [300, 2]], [[275, 1], [300, float('inf')]], [[300, 1], [350, 2]]):
            table['data'] = rows
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                normalize_project(raw)

    def test_reference_depth_changes_reporting_not_physical_intent(self):
        raw = conduction()
        source = raw['source']
        source['reference_depth'] = quantity(4, 'mm')
        with self.assertRaisesRegex(ValueError, 'reference_depth'):
            normalize_project(raw)
        source.update(dimension=2, planar_depth=quantity(2, 'mm'))
        spec, physical = normalize_project(raw)
        self.assertEqual(spec['source']['integral_scale'], .5)
        source['reference_depth'] = quantity(1, 'm')
        changed, intent = normalize_project(raw)
        self.assertEqual(intent, physical)
        self.assertEqual(changed['source']['integral_scale'], .002)

    def test_bad_references_units_conditions_and_reductions(self):
        for path, value in [
            ('regions.cold.material', 'absent'), ('regions.body.material', 'hot'), ('regions.body.zone', 'outer'),
            ('materials.cold.specific_heat_j_kg_k', None), ('materials.hot.viscosity_pa_s', float('nan')),
            ('materials.alloy.thermal_conductivity_w_m_k', 0), ('materials.alloy.viscosity_pa_s', 1),
            ('regions.extra', dict(kind='solid', zone='other', material='alloy')),
            ('interfaces.hot.region_a', 'body'), ('interfaces.hot.region_b', 'unknown'),
            ('interfaces.hot.shadow_zone', 'hot-in'), ('interfaces.hot.contact_resistance_m2_k_w', -1),
            ('interfaces.hot.contact_resistance_m2_k_w', None), ('interfaces.hot.kind', 'fluid-continuity'),
            ('boundaries.hot-feed.region', 'body'), ('boundaries.sink.heat_flux_w_m2', 0),
            ('boundaries.sink.ambient_temperature_k', 320), ('boundaries.cold-exit.temperature_k', None),
            ('boundaries.cold-exit.gauge_pressure', quantity(-200, 'kPa')),
            ('boundaries.cold-exit.gauge_pressure', quantity(1e308, 'kPa')),
            ('boundaries.cold-exit.gauge_pressure.unit', 'bar'), ('boundaries.hot-feed.mass_flow_kg_s', None),
            ('sources.generation.region', 'absent'), ('sources.generation.power_density_w_m3', float('inf')),
            ('sources.drive', dict(kind='momentum', region='body', force_density_n_m3=[0, 0, 1])),
            ('metrics.drop.reference_role', 'sink'), ('metrics.drop.reference_role', 'hot-feed'),
            ('metrics.drop.reduction', 'volume_average'), ('metrics.peak.field', 'pressure_pa'),
            ('metrics.peak.role', 'sink'), ('metrics.duty.reduction', 'max'), ('metrics.duty.absolute_tol', False),
            ('physics.energy', False), ('acceptance.energy_balance_rel_tol', None),
            ('characteristic_length.confirmed', False), ('confirmed', 1), ('source.dimension', 2),
            ('schema_version', 1), ('schema_version', 2), ('schema_version', 4),
        ]:
            with self.subTest(path=path, value=value), self.assertRaises(ValueError):
                raw = exchanger()
                obj = raw
                *parts, key = path.split('.')
                for part in parts:
                    obj = obj[part]
                obj[key] = value
                normalize_project(raw)


class RegionalProject(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.project = Path(init_project(root, 'regional')['project_dir'])
        self.file = self.project / 'project.json'
        self.run = self.project / 'runs' / 'intent'
        self.server = OmpMcpServer(backend_mode='fake', allowed_roots=[root])
        source = root / 'part.step'
        source.write_bytes(b'input for registration only')
        entry = register_input_file(self.project, source)
        self.raw = exchanger()
        self.raw['source'].update(rel_path=entry['rel_path'], sha256=entry['sha256'])
        self.file.write_text(json.dumps(self.raw))

    def test_discovery_cli_snapshot_and_physical_hash(self):
        schema = self.server.call_tool('api_discover', {'path': 'simulation_spec.v3'})['schema']
        if jsonschema is not None:
            jsonschema.validate(self.raw, schema)
        else:
            self.assertEqual(schema['properties']['schema_version']['const'], 3)
        legacy = self.server.call_tool('api_discover', {'path': 'simulation_spec'})['schema']
        self.assertEqual(legacy['properties']['schema_version']['const'], 2)
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(['check-project', str(self.project)]), 0)
        checked = json.loads(out.getvalue())
        self.assertFalse(self.run.exists())
        self.assertEqual(checked['counts']['regions'], 3)
        self.assertEqual(checked['route'], 'spec_only')
        self.assertEqual(checked['live_execution'], 'BLOCKED')
        created = self.server.call_tool('create_run', dict(run_dir=str(self.run), decision='check thermal intent'))
        self.assertEqual(created['route'], 'spec_only', created)
        store = RunStore(self.run)
        integrity = store.verify_spec_snapshot_integrity()
        self.assertTrue(integrity['anchored'] and integrity['ok'])
        self.assertEqual(integrity['physical_sha256'], checked['physical_sha256'])
        self.assertEqual(integrity['spec']['materials']['cold']['density_kg_m3'], 999)
        self.assertEqual(integrity['spec']['materials']['hot']['density_kg_m3'], 1.1)
        self.assertNotIn('fluid', integrity['spec'])
        for group, role, key, value in [('materials','alloy','thermal_conductivity_w_m_k', 48),
                                        ('regions','hot','material','cold'), ('interfaces','cold','contact_resistance_m2_k_w', .01),
                                        ('sources','generation','power_density_w_m3', -20), ('metrics','peak','reduction','min')]:
            changed = deepcopy(self.raw)
            if group == 'regions':
                changed['regions']['cold']['material'] = 'hot'
            changed[group][role][key] = value
            self.file.write_text(json.dumps(changed))
            self.assertNotEqual(check_project(self.project)['physical_sha256'], checked['physical_sha256'])
        self.assertEqual(store.verify_spec_snapshot_integrity()['physical_sha256'], checked['physical_sha256'])

    def test_preflight_and_freeze_reject_ambiguous_or_unbound_intent(self):
        valid = json.dumps(self.raw)
        for data, error in [(json.dumps(dict(self.raw, solution={})), 'unsupported_route'),
                            (json.dumps(dict(self.raw, mesh={})), 'unsupported_route'),
                            (valid.replace('"body": {', '"body": {}, "body": {'), 'invalid_specification'),
                            (valid.replace('"region_b": "body"', '"region_b": "missing"'), 'invalid_specification'),
                            (valid.replace(self.raw['source']['sha256'], 'a'*64), 'source_not_registered')]:
            self.file.write_text(data)
            for action in (check_project, lambda p: init_project_run(p, decision='check', run_id='intent')):
                with self.subTest(error=error), self.assertRaises(ProjectError) as ctx:
                    action(self.project)
                self.assertEqual(ctx.exception.code, error)
                self.assertFalse(self.run.exists())

    def test_benchmark_repeated_prepare_preserves_history_and_cannot_submit_without_grant(self):
        from demo.pyfluent_cases import prepare_live_run, submit_live_run
        raw = executable(self.raw)
        raw.update(execution='regional_solve', solution=dict(initialization='hybrid', stages=[dict(iterations=200)]))
        raw['acceptance']['energy_reference_w'] = 10.
        mesh = self.project.parent / 'assembly.msh'
        mesh.write_bytes(b'registration only')
        raw['source']['sha256'] = register_input_file(self.project, mesh)['sha256']
        self.file.write_text(json.dumps(raw))
        first = Path(prepare_live_run(self.project, backend_mode='fake')['run_dir'])
        snapshot = (first / 'input/spec-snapshot.json').read_bytes()
        second = Path(prepare_live_run(self.project, backend_mode='fake')['run_dir'])
        self.assertNotEqual(first, second)
        self.assertEqual((first / 'input/spec-snapshot.json').read_bytes(), snapshot)
        for run in (first, second):
            with self.assertRaisesRegex(ValueError, 'operation_not_verified'):
                submit_live_run(run)
            self.assertFalse(RunStore(run).has_activated_grant())
            self.assertIsNone(RunStore(run).get_kv('solve_job'))

    def test_opt_in_preview_never_unlocks_fake_execution_or_acceptance(self):
        raw = executable(self.raw)
        mesh = self.project.parent/'assembly.msh'
        mesh.write_bytes(b'registration only')
        raw['source']['sha256'] = register_input_file(self.project, mesh)['sha256']
        self.file.write_text(json.dumps(raw))
        self.assertEqual(check_project(self.project)['route'], 'regional_setup')
        init_project_run(self.project, decision='qualification', run_id=self.run.name)
        args = dict(run_dir=str(self.run))
        self.server.call_tool('set_workflow_phase', dict(args, layer='solve'))
        req = dict(args, patch={'regional_setup': True})
        plan = self.server.call_tool('cfd_transaction', dict(req, dry_run=True))
        self.assertEqual(plan['status'], 'preview', plan)
        result = self.server.call_tool('cfd_transaction', dict(req, preview_sha256=plan['preview_sha256'], idempotency_key='attempt'))
        self.assertEqual(result['error_code'], 'live_solver_required')
        self.assertEqual(self.server.call_tool('solve_control', dict(args, action='submit'))['error_code'], 'unsupported_route')
        self.assertEqual(RunStore(self.run).list_transactions(), [])
        self.assertEqual(self.server.call_tool('flux_audit', dict(args, observed_metrics={}))['overall_verdict'], 'UNKNOWN')

    def test_solver_patches_and_gate_never_treat_spec_as_evidence(self):
        init_project_run(self.project, decision='check', run_id='intent')
        store = RunStore(self.run)
        spec = store.verify_spec_snapshot_integrity()['spec']
        ir = CaseSpecIR.from_raw(spec)
        for patch in ({'solve_spec': True}, {'iterations': 10}, {'load_source': True}, {'build_mesh': True},
                      {'register_boundary_areas': True}, {'recovery': {}}):
            with self.subTest(patch=patch), self.assertRaises(UnsupportedRoute):
                compile_transaction_plan(ir, patch, registered_source='input')
        self.assertEqual(precheck_transaction(spec, {'iterations': 1})['overall_verdict'], 'BLOCKED')
        metrics = dict(mass_balance_rel_err=0, energy_balance_rel_err=0)
        self.assertEqual(reconcile_post_solve(spec, metrics)['overall_verdict'], 'UNKNOWN')
        args = dict(run_dir=str(self.run))
        self.assertEqual(self.server.call_tool('connect', args)['error_code'], 'unsupported_route')
        self.server.call_tool('set_workflow_phase', dict(args, layer='solve'))
        for tool, opts in [('cfd_transaction', dict(dry_run=True, patch={'solve_spec': True})),
                           ('cfd_transaction', dict(dry_run=True, patch={'iterations': 1})),
                           ('solve_control', dict(action='submit'))]:
            result = self.server.call_tool(tool, dict(args, **opts))
            self.assertEqual(result.get('error_code'), 'unsupported_route', result)
        self.assertEqual(store.list_transactions(), [])
        self.assertIsNone(store.get_kv('solve_job'))
        audit = self.server.call_tool('flux_audit', dict(args, observed_metrics=metrics))
        self.assertEqual(audit['overall_verdict'], 'UNKNOWN')
        for verdict in (Verdict.EVIDENCE_COMPLETE, Verdict.PASS, Verdict.FAIL_ACCEPTED):
            with self.assertRaisesRegex(RunStoreError, 'regional_spec_only'):
                store.set_gate(gate_id='delivery', verdict=verdict, reason='no evidence', allow_physical_pass=True)
