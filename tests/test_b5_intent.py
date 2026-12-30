"""Offline compiler contract: retained intent and executable projections do not share mutable state."""
import json
import tempfile
import unittest
from pathlib import Path

from omp_platform.tx.case_spec_ir import CaseSpecIR, PatchOp, compile_transaction_plan
from demo.pyfluent_cases import compile_demo_graph
from tests.test_m3_meshing import cad_graph
from omp_platform.ir import compile_case_graph
from omp_platform.tx.spec_compiler import prepare_spec_snapshot


def example_graph(example, file='spec.json'):
    path = Path(__file__).parents[1] / 'demo' / 'basic-flow-heat-mixing' / example / file
    raw = json.loads(path.read_bytes())
    if example == '04-species-transport':
        raw['execution']['stages'][0]['monitor'] = dict(
            batch_iterations=10, window=2, min_span_iterations=50, consecutive=3,
            absolute_tol_kg_s=1e-6, relative_tol=.001, max_sample_age_s=60)
    return raw


class Intent(unittest.TestCase):
    def test_spec_is_a_bounded_value_not_a_snapshot_of_the_run(self):
        raw = example_graph('04-species-transport')
        raw['observations']['exit'] = dict(target=dict(kind='boundary', role='outlet'),
                                           field=dict(kind='standard', name='pressure'), reduction='area-average')
        graph = compile_case_graph(raw)['spec']
        graph.update(grant={'allow_actions': ['solve']}, worker_pid=25, host={'build_id': 'A'},
                     live_budget={'remaining': 100}, future_blob={'unreviewed': True})
        graph['resources']['remaining_s'] = 30
        plan = compile_transaction_plan(graph, {'solve_spec': True}, registered_source='registered')
        ir = plan.spec_ir
        self.assertFalse(ir.extras.keys() & {'grant', 'worker_pid', 'host', 'live_budget', 'future_blob', 'resources'})
        self.assertEqual(ir.schema_version, 4)
        self.assertEqual(ir.source['coord_unit'], 'mm')
        self.assertEqual(ir.physics['species']['components'][0], 'ch4')
        self.assertEqual(ir.extras['acceptance'], graph['acceptance'])
        self.assertEqual(ir.physics, graph['physics'])
        graph['source']['coord_unit'] = 'm'
        graph['physics']['species']['components'].clear()
        ir.physics['species']['components'].append('new')
        ir.execution['stages'].clear()
        ir.extras['observations']['exit']['target'].clear()
        self.assertFalse(hasattr(plan, 'context'))
        self.assertNotIn('remaining_s', plan.limits)
        self.assertEqual(plan.limits['max_cores'], raw['resources']['cores'])
        self.assertEqual(plan.ops[0].params['coord_unit'], 'mm')
        outlet = ir.extras['observations']['exit']['target']['role']
        self.assertEqual(ir.extras['expanded_boundaries'][outlet]['zone'], 'pressure-outlet-9')
        components = ir.physics['species']['components']
        self.assertEqual(components, ['ch4', 'o2', 'co2', 'h2o', 'n2'])
        self.assertEqual(plan.ops[2].params['species'], components)
        self.assertEqual(ir.extras['acceptance']['relative_tolerances'], raw['acceptance']['relative_tolerances'])
        self.assertEqual(plan.ops[-2].params['monitor']['residual_limits']['energy'], 1e-7)

    def test_recipe_provenance_is_owned_by_prepared_snapshot(self):
        derivation = {'route': {'sources': ['one']}}
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'project.json'
            source.write_text('{"regime":{"energy":true}}', encoding='utf-8')
            snapshot = prepare_spec_snapshot(source, mesh_derivation=derivation)
        derivation['route']['sources'].append('two')
        self.assertEqual(snapshot['mesh_derivation']['route']['sources'], ['one'])

    def test_runtime_values_do_not_hide_in_legacy_physical_scalars(self):
        for spec in ({'fluid': {'density_kg_m3': {'grant': 'wrong'}}},
                     {'operating_point': {'target_mass_flow_kg_s': {'pid': 12}}},
                     {'operating_point': {'heated_boundary': {'session': 'wrong'}}}):
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                CaseSpecIR.from_raw(spec)

    def test_explicit_ir_takes_ownership_and_preserves_physical_names(self):
        extra = {'bindings': {'pid': {'zone': 'pressure-port'}}, 'resource_limits': {'max_cores': 4},
                 'grant_id': 'not-a-physical-field'}
        ir = CaseSpecIR(extras=extra)
        extra['bindings']['pid'].clear()
        extra['resource_limits']['max_cores'] = 64
        self.assertEqual(ir.extras['bindings']['pid']['zone'], 'pressure-port')
        self.assertNotIn('grant_id', ir.extras)
        self.assertEqual(ir.limits['max_cores'], 4)
        with self.assertRaises(TypeError):
            ir.limits['max_cores'] = 64

    def test_normalized_schedule_cannot_choose_between_conflicting_controls(self):
        for key, value in (('initial_relaxation', {'urf_pressure': .3, 'urf_momentum': .4}),
                           ('initial_relaxation', {'urf_pressure': True}), ('stages', []),
                           ('stages', [{'iterations': True}])):
            raw = example_graph('04-species-transport')
            raw['execution'][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                compile_transaction_plan(compile_case_graph(raw)['spec'], {'solve_spec': True}, registered_source='registered')

    def test_nested_governance_and_nonfinite_controls_are_not_physics(self):
        for key, value in (('grant_id', 'operator'), ('pid', 6), ('budget', {'remaining_s': 1}),
                           ('absolute_tol_kg_s', float('nan'))):
            raw = example_graph('04-species-transport')
            raw['execution']['stages'][0]['monitor'][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                compile_transaction_plan(compile_case_graph(raw)['spec'], {'solve_spec': True}, registered_source='registered')

    def test_regional_materials_sources_and_reports_survive_reuse(self):
        raw = example_graph('02-conjugate-heat-transfer')
        raw['observations']['solid_temp'] = dict(target=dict(kind='region', role='solid_sweep'),
                                                field=dict(kind='standard', name='temperature'), reduction='max')
        spec = compile_demo_graph('02-conjugate-heat-transfer', raw)['spec']
        plan = compile_transaction_plan(spec, {'solve_spec': True}, registered_source='registered')
        ir = plan.spec_ir
        self.assertEqual(ir.execution, spec['execution'])
        spec['materials'].clear()
        ir.extras['topology']['regions'].clear()
        setup = ir.extras
        self.assertEqual(set(setup['materials']), {'air', 'aluminum', 'copper'})
        region = setup['observations']['solid_temp']['target']['role']
        self.assertEqual(setup['topology']['regions'][region]['zone'], 'solid-sweep-fin')
        self.assertEqual(setup['acceptance']['energy_reference_w'], 5.)
        self.assertEqual(setup['sources'], spec['sources'])
        self.assertEqual(setup['observations'], spec['observations'])
        self.assertEqual(setup['topology']['periodic_pairs'], spec['topology']['periodic_pairs'])
        self.assertTrue(plan.expected_readback['final_verified'])

    def test_no_alias_between_inputs_plan_summary_and_execution(self):
        request = dict(symptom='stagnation', current_residual=.02, proposed_changes={'urf_pressure': .2})
        plan = compile_transaction_plan({}, {'recovery': request})
        request['proposed_changes']['urf_pressure'] = .9
        self.assertEqual(plan.normalized_patch['recovery']['proposed_changes']['urf_pressure'], .2)
        plan.normalized_patch['recovery']['proposed_changes'].clear()
        self.assertEqual(plan.normalized_patch['recovery']['proposed_changes']['urf_pressure'], .2)
        self.assertEqual(plan.ops[0].params['value'], .2)
        areas = {'inlet': .5}
        area_plan = compile_transaction_plan({}, {'register_boundary_areas': True}, boundary_areas=areas)
        areas.clear()
        area_plan.expected_readback['boundary_areas'].clear()
        area_plan.boundary_areas.clear()
        summary = area_plan.to_summary_dict()
        summary['compiled_ops'][0]['params']['boundary_areas'].clear()
        summary['expected_readback']['boundary_areas'].clear()
        summary['precheck']['checks'].append({'verdict': 'BLOCKED'})
        self.assertEqual(area_plan.expected_readback['boundary_areas'], {'inlet': .5})
        self.assertEqual(area_plan.boundary_areas, {'inlet': .5})
        self.assertEqual(area_plan.ops[0].params['boundary_areas'], {'inlet': .5})
        self.assertEqual(area_plan.precheck['checks'], [])
        with self.assertRaises(TypeError):
            area_plan.ops[0] = plan.ops[0]

    def test_no_operations_with_incomplete_or_blocked_precheck(self):
        spec = {'operating_point': {'target_mass_flow_kg_s': 1.}, 'fluid': {'density_kg_m3': 1.}}
        patch = {'boundary': 'inlet', 'velocity_m_s': .5}
        for strict, verdict in ((False, 'UNKNOWN'), (True, 'BLOCKED')):
            plan = compile_transaction_plan(spec, patch, strict_missing_areas=strict)
            self.assertEqual(plan.precheck['overall_verdict'], verdict)
            self.assertFalse(plan.ops)
            self.assertEqual(plan.to_summary_dict()['compiled_ops'], [])
        plan.to_summary_dict()['precheck']['checks'][0]['repair']['field'] = 'iterations'
        self.assertEqual(plan.precheck['checks'][0]['repair']['field'], 'boundary_areas')

    def test_cad_binding_is_a_new_frozen_plan(self):
        spec = compile_case_graph(cad_graph())['spec']
        plan = compile_transaction_plan(spec, {'build_mesh': True}, registered_source='registered')
        cad = {'roles': {'feed': [{'area_m2': .01}]}}
        sizing = {'targets': [1., 2.]}
        bound = plan.bind_mesh(cad, sizing)
        cad['roles'].clear()
        sizing['targets'].clear()
        self.assertNotIn('cad', plan.ops[0].params)
        self.assertNotIn('mesh_sizing', plan.precheck)
        self.assertEqual(bound.ops[0].params['cad']['roles']['feed'][0]['area_m2'], .01)
        self.assertEqual(bound.precheck['mesh_sizing']['targets'], [1., 2.])
        self.assertEqual(bound.expected_readback, plan.expected_readback)
        with self.assertRaises(ValueError):
            compile_transaction_plan({}, {'iterations': 1}).bind_mesh(cad, sizing)

    def test_reordered_maps_preserve_operation_and_report_order(self):
        spec = example_graph('04-species-transport')
        def compile_summary(spec):
            plan = compile_transaction_plan(compile_case_graph(spec)['spec'], {'solve_spec': True}, registered_source='registered')
            return json.dumps(plan.to_summary_dict(), allow_nan=False)
        first = compile_summary(spec)
        spec['boundaries'] = dict(reversed(spec['boundaries'].items()))
        spec['execution'] = dict(reversed(spec['execution'].items()))
        self.assertEqual(compile_summary(spec), first)

    def test_operation_owns_its_tree_and_exports_independent_parameters(self):
        controls = {'monitor': {'observables': [{'role': 'outlet'}]}}
        op = PatchOp('solve_stage', 30, controls)
        for tree in (controls, op.params, op.to_dict()['params']):
            tree['monitor']['observables'][0]['role'] = 'inlet'
            tree['monitor']['observables'].append({})
            self.assertEqual(op.params['monitor']['observables'], [{'role': 'outlet'}])
