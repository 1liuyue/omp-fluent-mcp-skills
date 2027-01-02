"""Exercise compiled operations against a restricted SP0 SDK, without a RunStore."""
from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import h5py

from omp_platform.tx import compile_transaction_plan
from omp_platform.ir import compile_case_graph
from tests._demo_fixtures import sdk_flow_spec
from pyfluent_mcp_compat.backends import FakeFluentBackend, PyFluentBackend


class NS(SimpleNamespace):
    def is_active(self):
        return True


class Setting:
    def __init__(self, value, writes):
        self.value = value
        self.writes = writes

    def get_state(self):
        return self.value

    def set_state(self, value):
        self.writes.append(value)
        self.value = value

    def allowed_values(self):
        return [self.value]

    def is_active(self):
        return True


class Group(dict):
    def is_active(self):
        return True

    def get_object_names(self):
        return list(self)


class Zones(NS):
    def get_state(self):
        return {kind: dict.fromkeys(group, {}) for kind, group in vars(self).items()}


class Reports(Group):
    def delete(self, name):
        del self[name]

    def create(self, name):
        self[name] = NS(report_type=Setting(None, []), surface_names=Setting(None, []), field=Setting(None, []))
        return self[name]


class Criteria(Group):
    def get_state(self):
        return {name: {k: v.get_state() for k, v in vars(eq).items()} for name, eq in self.items()}


class SolverSDK:
    """Only SDK operations for a single laminar, isothermal stage. No policy or plan access."""

    def __init__(self):
        self.writes = []
        self.ready = False
        self.healthy = True
        self.reloaded_density = 1.2
        self.health_check = NS(is_serving=True)
        self.application_runtime = NS(get_build_info=lambda: NS(build_id='isolated-SP0'),
                                      is_solution_data_available=lambda: self.ready)
        self.transcript = NS(start=self.start, register_callback=self.register,
                             unregister_callback=self.unregister, stop=self.stop)

        def value(v):
            return Setting(v, self.writes)

        def constant(v):
            return NS(option=value('constant'), value=value(v))

        models = NS(viscous=NS(model=value('laminar')), species=NS(model=NS(option=value('off'))),
                    energy=NS(enabled=value(False)))
        general = NS(solver=NS(type=value('pressure-based'), time=value('steady')),
                     operating_conditions=NS(operating_pressure=value(101325.)))
        fluid = NS(density=constant(1.2), viscosity=constant(1.8e-5))
        material = NS(fluid=Group(air=fluid))
        cells = Zones(fluid=Group(fluid=NS(general=NS(material=value('air')))), solid=Group())
        inlet = NS(momentum=NS(velocity=constant(0.), reference_frame=value('Absolute'),
                               velocity_specification_method=value('Magnitude, Normal to Boundary')))
        outlet = NS(momentum=NS(gauge_pressure=constant(0.)))
        faces = Zones(velocity_inlet=Group(inlet=inlet), pressure_outlet=Group(outlet=outlet))
        for name in ("wall", "axis", "symmetry", "mass_flow_inlet", "pressure_inlet", "pressure_far_field",
                     "outflow", "fan", "porous_jump"):
            setattr(faces, name, Group())
        setup = NS(models=models, general=general, materials=material, cell_zone_conditions=cells,
                   boundary_conditions=faces)
        inactive = NS(is_active=lambda: False)
        methods = NS(p_v_coupling=inactive, discretization_scheme=value({'mom': 'second-order-upwind'}))
        controls = NS(p_v_controls=inactive, relaxation_factor=inactive,
                      under_relaxation=value({'pressure': .3, 'mom': .7}),
                      pseudo_time_explicit_relaxation_factor=inactive, equations=value({'flow': True}))
        equations = Criteria({k: NS(monitor=value(True), check_convergence=value(True), absolute_criteria=value(.001))
                              for k in ('continuity', 'x-velocity', 'y-velocity', 'z-velocity')})
        options = value(dict(criterion_type='absolute', normalize=False, print=True,
                             residual_values=dict(scale_residuals=True, compute_local_scale=False)))
        options.criterion_type = value('absolute')
        monitor = NS(residual=NS(equations=equations, options=options))
        reports = NS(surface=Reports(), compute=self.compute)
        solution = NS(initialization=NS(hybrid_initialize=self.initialize), methods=methods, controls=controls,
                      monitor=monitor, run_calculation=NS(iterate=self.iterate), report_definitions=reports)
        files = NS(read_mesh=self.load, start_transcript=self.start, stop_transcript=self.stop,
                   write_case_data=self.save, read_case_data=self.reload)
        self.settings = NS(setup=setup, solution=solution, file=files, mesh=NS(check=self.mesh_check))

    def get_fluent_version(self):
        return NS(value='24.2.0')

    def start(self, *, file_name, write_to_stdout=False):
        self.output = Path(file_name)

    def register(self, callback):
        self.callback = callback
        return callback

    def unregister(self, callback):
        del self.callback

    def stop(self):
        del self.output

    def load(self, *, file_name):
        self.writes.append('load')
        self.ready = False

    def mesh_check(self):
        text = (' Domain Extents:\n' + ''.join(
            f'   {axis}-coordinate: min (m) = 0.0, max (m) = 1.0\n' for axis in 'xyz'))
        text += 'minimum volume (m3): 0.1\nminimum face area (m2): 0.25\nChecking mesh... Done.\n'
        self.output.write_text(text, encoding='ascii')
        self.callback(text)

    def initialize(self):
        self.writes.append('initialize')
        self.ready = True

    def iterate(self, *, iter_count):
        self.writes.append(('iterate', iter_count))
        self.output.write_text('iter continuity x-velocity y-velocity z-velocity time/iter\n'
                               '1 1e-4 2e-4 3e-4 4e-4 0:00:00 0\n', encoding='ascii')

    def save(self, *, file_name):
        self.writes.append('save')
        base = Path(file_name)
        with h5py.File(base.with_suffix('.cas.h5'), 'w') as case, h5py.File(base.with_suffix('.dat.h5'), 'w') as data:
            for key in ('Version', 'Solver', 'Origin'):
                case['settings/' + key] = data['settings/' + key] = [b'fixture']
            data['settings/Case File'] = [base.with_suffix('.cas.h5').name.encode()]
            mesh = case.create_group('meshes/1')
            mesh.attrs.update(cellCount=1, dimension=3)
            mesh['nodes/coords/1'] = [[0., 0., 0.], [1., 1., 1.]]
            case['settings/Thread Variables'] = [b'(39 (1 fluid fluid 1)())']
            mesh['cells/zoneTopology/name'] = [b'fluid']
            mesh['cells/zoneTopology/id'] = [1]
            mesh['cells/zoneTopology/zoneType'] = [1]
            mesh['cells/zoneTopology/minId'] = [1]
            mesh['cells/zoneTopology/maxId'] = [1]
            for field in ('SV_P', 'SV_U', 'SV_V', 'SV_W'):
                data.create_dataset(f'results/1/phase-1/cells/{field}/1', data=[1.]).attrs.update(minId=1,maxId=1)

    def reload(self, *, file_name):
        self.writes.append('reload')
        self.ready = self.healthy
        self.settings.setup.materials.fluid['air'].density.value.value = self.reloaded_density

    def compute(self, *, report_defs):
        reports = self.settings.solution.report_definitions.surface
        flux = {'inlet': 2.42, 'outlet': -2.41}
        return [{name: [flux[reports[name].surface_names.value[0]]]} for name in report_defs]

    def wait_process_finished(self, wait):
        return True

    def cold_session(self):
        new = SolverSDK()
        new.writes = self.writes
        new.settings.setup = self.settings.setup
        new.healthy, new.reloaded_density = self.healthy, self.reloaded_density
        return new

    def exit(self):
        self.writes.append('exit')


class SolveTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = self.root / 'cells.msh.h5'
        path.write_bytes(b'isolated SDK mesh')
        raw = sdk_flow_spec()
        raw["source"]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        self.graph = compile_case_graph(raw)
        self.plan = compile_transaction_plan(self.graph["spec"], {'solve_spec': True}, registered_source=str(path))

    def adapter(self, backend):
        from pyfluent_mcp_compat.fluent242.adapter import Fluent242Adapter
        from omp_platform.store import RunStore
        store = RunStore(Path(self.enterContext(tempfile.TemporaryDirectory())))
        store.init_run(decision="offline SDK")
        adapter = Fluent242Adapter(backend, store)
        adapter.graph = self.graph
        adapter.spec = self.graph["spec"]
        adapter.host_fingerprint = "a"*64
        adapter.paths = {adapter.spec["source"]["rel_path"]: self.root / "cells.msh.h5"}
        return adapter

    def run_solver(self, sdk, directory, *, revoke=None):
        from omp_platform.tx.execution import SolveControl

        def check():
            if revoke is not None and revoke in sdk.writes:
                raise PermissionError('revoked')

        def unexpected(*args):
            self.fail('Unscheduled callback')

        control = SolveControl(check=check, current_tx=lambda: 'isolated', segmented=False, resume=None,
                               host=dict(build_id='isolated-SP0', product_version='24.2.0', service_pack=0),
                               restored=unexpected, configure=lambda i: self.assertEqual(i, 0), configured=unexpected,
                               monitor=unexpected, transient=unexpected, final_directory=lambda: directory / 'candidate',
                               udf_retry=unexpected)
        from tests.test_execution_closure import LocalEndpoint
        sessions = iter([sdk, sdk.cold_session()])

        def launch(**kwargs):
            current = next(sessions)
            process = LocalEndpoint()
            process.finished, process.exit_error = True, False
            self.addCleanup(process.close)
            current.connection_properties = process.launch(**kwargs).connection_properties
            current.wait_process_finished = process.wait_process_finished
            def exit_session():
                current.writes.append("exit")
                process.exit()
            current.exit = exit_session
            return current
        backend = PyFluentBackend(work_dir=directory, launcher=launch)
        backend.connect()
        try:
            adapter = self.adapter(backend)
            result = adapter.solve_plan(self.plan, control)
            observed = adapter.readback(list(self.plan.expected_readback))
            self.assertEqual(observed['boundary_zones'], {'inlet': 'velocity-inlet', 'outlet': 'pressure-outlet'})
            self.assertIs(observed['final_verified'], True)
            return result
        finally:
            backend.disconnect()

    def test_one_plan_in_two_independent_sessions_returns_observations_only(self):
        first, second = SolverSDK(), SolverSDK()
        a = self.run_solver(first, self.root / 'a')
        b = self.run_solver(second, self.root / 'b')
        self.assertEqual(first.writes, second.writes)
        self.assertIn(('iterate', 1), first.writes)
        self.assertEqual(a, b)
        self.assertEqual(a['reload_receipt']['tier1_readback']['setup.materials.fluid.["air"].density.value'], 1.2)
        self.assertEqual(a['fluxes']['mass']['fluxes']['inlet'], 2.42)
        self.assertNotIn('publication_origin', a)
        directory = self.root / 'a' / 'candidate'
        self.assertEqual(sorted(p.name for p in directory.iterdir()), ['final.cas.h5', 'final.dat.h5'])
        for ext in ('cas', 'dat'):
            digest = hashlib.sha256((directory / f'final.{ext}.h5').read_bytes()).hexdigest()
            self.assertEqual(a[f'{ext}_sha256'], digest)

    def test_missing_nonfinite_or_contradictory_reload_is_not_a_solution(self):
        for i, value in enumerate((None, float('nan'), 1.20000001, 1.8)):
            sdk = SolverSDK()
            sdk.reloaded_density = value
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'density'):
                self.run_solver(sdk, self.root / str(i))
            self.assertEqual(sdk.writes[-2:], ['reload', 'exit'])

    def test_solve_schedule_cannot_be_partially_executed_as_a_manual_patch(self):
        sdk = SolverSDK()
        backend = PyFluentBackend(work_dir=self.root, launcher=lambda **_: sdk)
        backend.connect()
        self.addCleanup(backend.disconnect)
        with self.assertRaisesRegex(ValueError, 'solve_plan'):
            backend.apply_plan(self.plan, lambda: self.assertTrue(backend.connected))
        self.assertEqual(sdk.writes, [])

    def test_load_does_not_accept_same_named_solid_as_fluid(self):
        sdk = SolverSDK()
        cells = sdk.settings.setup.cell_zone_conditions
        cells.solid['fluid'] = cells.fluid.pop('fluid')
        backend = PyFluentBackend(work_dir=self.root, launcher=lambda **_: sdk)
        backend.connect()
        self.addCleanup(backend.disconnect)
        path = self.plan.ops[0].params['source_path']
        adapter = self.adapter(backend)
        with self.assertRaisesRegex(ValueError, 'fluid'):
            adapter.apply_plan(self.plan, lambda: self.assertTrue(backend.connected))
        self.assertEqual(sdk.writes, ['load'])

    def test_mismatched_live_build_cannot_load_the_mesh(self):
        sdk = SolverSDK()
        sdk.application_runtime.get_build_info = lambda: NS(build_id='other')
        with self.assertRaisesRegex(ValueError, 'build or health'):
            self.run_solver(sdk, self.root)
        self.assertEqual(sdk.writes, ['exit'])

    def test_revoke_between_save_and_reload_stops_new_writes(self):
        sdk = SolverSDK()
        with self.assertRaisesRegex(PermissionError, 'revoked'):
            self.run_solver(sdk, self.root, revoke='save')
        self.assertEqual(sdk.writes[-2:], ['save', 'exit'])

    def test_solution_flag_must_be_true_after_reload(self):
        sdk = SolverSDK()
        sdk.healthy = 'yes'
        with self.assertRaisesRegex(ValueError, 'cold_solution_unverified'):
            self.run_solver(sdk, self.root)
        self.assertEqual(sdk.writes[-2:], ['reload', 'exit'])


class AdapterTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.writes = []
        self.viscous = NS(model=Setting('laminar', self.writes), k_omega_model=Setting(None, self.writes))
        self.models = NS(viscous=self.viscous, energy=NS(enabled=Setting(True, self.writes)))
        self.sdk = NS(settings=NS(setup=NS(models=self.models)), exit=lambda: None)
        self.backend = PyFluentBackend(work_dir=root, launcher=lambda **_: self.sdk)
        self.backend.connect()
        self.addCleanup(self.backend.disconnect)

    def test_only_live_complete_healthy_sp0_identity_can_be_bound(self):
        self.sdk.health_check = NS(is_serving=True)
        self.sdk.get_fluent_version = lambda: NS(value='24.2.0')
        build = NS(build_id=10192)
        self.sdk.application_runtime = NS(get_build_info=lambda: build)
        self.assertEqual(self.backend.execution_identity(), dict(build_id='10192', product_version='24.2.0',
                                                                 dimension=3, cores=2, mode='solver'))
        for bad in (None, False, 0, '', 'unknown', ' ', float('nan')):
            build.build_id = bad
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.backend.execution_identity()
        build.build_id = 10192
        self.sdk.health_check.is_serving = 'false'
        with self.assertRaises(ValueError):
            self.backend.execution_identity()
        self.sdk.health_check.is_serving = True
        self.sdk.get_fluent_version = lambda: NS(value='24.2.5')
        with self.assertRaises(ValueError):
            self.backend.execution_identity()

    def test_lost_ownership_cannot_compensate_by_closing_a_session(self):
        self.sdk.scheme = NS(eval=lambda _: False)
        self.sdk.settings.file = NS(read_data=NS(is_active=lambda: False))
        ref = self.backend.source_checkpoint('before-load', check=lambda: self.assertTrue(self.backend.connected))

        def revoked():
            raise PermissionError('lost lease')

        with self.assertRaisesRegex(PermissionError, 'lost lease'):
            self.backend.rollback(ref, check=revoked)
        self.assertTrue(self.backend.connected)

    def test_unknown_read_data_status_cannot_prove_an_empty_baseline(self):
        self.sdk.scheme = NS(eval=lambda _: False)
        self.sdk.settings.file = NS(read_data=NS(is_active=lambda: None))
        with self.assertRaisesRegex(ValueError, 'empty solver baseline'):
            self.backend.source_checkpoint('before-load', check=lambda: self.assertTrue(self.backend.connected))

    def test_revocation_blocks_first_rpc_and_next_rpc_in_same_operation(self):
        plan = compile_transaction_plan({}, {'turbulence_model': 'sst-k-omega'})
        for permitted, expected in enumerate(([], ['k-omega'])):
            def check():
                if len(self.writes) >= permitted:
                    raise PermissionError('revoked')

            with self.assertRaisesRegex(PermissionError, 'revoked'):
                self.backend.apply_plan(plan, check)
            self.assertEqual(self.writes, expected)

    def test_revocation_between_compound_patch_operations_prevents_model_write(self):
        plan = compile_transaction_plan({}, {'energy_enabled': False, 'turbulence_model': 'sst-k-omega'})

        def check():
            if self.models.energy.enabled.value is False:
                raise PermissionError('revoked')

        with self.assertRaisesRegex(PermissionError, 'revoked'):
            self.backend.apply_plan(plan, check)
        self.assertEqual(self.writes, [False])
        self.assertEqual(self.viscous.model.value, 'laminar')

    def test_fmg_cannot_issue_second_initialization_after_revoke(self):
        self.sdk.settings.solution = NS(initialization=NS(
            hybrid_initialize=lambda: self.writes.append('hybrid'),
            fmg=NS(fmg_initialize=lambda: self.writes.append('fmg'))))

        def check():
            if self.writes:
                raise PermissionError('revoked')

        with self.assertRaisesRegex(PermissionError, 'revoked'):
            self.backend.initialize('fmg', check=check)
        self.assertEqual(self.writes, ['hybrid'])

    def test_missing_and_wrong_type_settings_never_become_observations(self):
        count = Setting(None, self.writes)
        self.sdk.settings.solution = NS(run_calculation=NS(iter_count=count))
        self.viscous.model.value = 'k-epsilon'
        self.assertIsNone(self.backend.readback(['turbulence_model'])['turbulence_model'])
        for invalid in (None, '0', 0, 1, [], 'false'):
            self.models.energy.enabled.value = invalid
            self.assertIsNone(self.backend.readback(['energy_enabled'])['energy_enabled'])
        for invalid in (None, '5', 5.7, True, 0, -1, float('nan')):
            count.value = invalid
            self.assertIsNone(self.backend.readback(['iterations'])['iterations'])
        self.models.energy.enabled.value = False
        count.value = 7
        self.assertEqual(self.backend.readback(['energy_enabled', 'iterations']),
                         {'energy_enabled': False, 'iterations': 7})

    def test_read_state_does_not_restore_write_targets_on_missing_readback(self):
        plan = compile_transaction_plan({}, {'energy_enabled': False, 'turbulence_model': 'sst-k-omega'})
        self.backend.apply_plan(plan, lambda: self.assertTrue(self.backend.connected))
        self.models.energy.enabled.value = True
        self.viscous.k_omega_model.value = None
        observed = self.backend.read_state()
        self.assertIs(observed['energy_enabled'], True)
        self.assertIsNone(observed['turbulence_model'])

    def test_boundary_identity_and_values_require_native_observations(self):
        node = lambda value: Setting(value, self.writes)
        velocity, flux = node(0.), node(0.)
        inlet = NS(momentum=NS(velocity=NS(value=velocity), reference_frame=node('Absolute'),
                               velocity_specification_method=node('Magnitude, Normal to Boundary')))
        wall = NS(thermal=NS(heat_flux=NS(value=flux), thermal_condition=node('heat flux')))
        groups = NS(velocity_inlet=Group(feed=inlet), wall=Group(skin=wall))
        self.sdk.settings.setup.boundary_conditions = groups
        plan = compile_transaction_plan({}, dict(boundary='feed', velocity_m_s=2.,
                                                 thermal_boundary='skin', heat_flux_w_m2=10.))
        self.backend.apply_plan(plan, lambda: self.assertTrue(self.backend.connected))
        keys = ['boundary', 'thermal_boundary', 'velocity_m_s', 'heat_flux_w_m2']
        velocity.value, flux.value = 2.1, 11.
        self.assertEqual(self.backend.readback(keys), dict(boundary='feed', thermal_boundary='skin',
                                                         velocity_m_s=2.1, heat_flux_w_m2=11.))
        wall.thermal.thermal_condition.value = 'temperature'
        self.assertIsNone(self.backend.readback(['heat_flux_w_m2'])['heat_flux_w_m2'])
        wall.thermal.thermal_condition.value = 'heat flux'
        velocity.value, flux.value = float('nan'), True
        self.assertEqual(self.backend.readback(keys[2:]), dict(velocity_m_s=None, heat_flux_w_m2=None))
        # A cached SDK object can still answer after its zone was removed.
        groups.velocity_inlet.get_object_names = lambda: ['other']
        groups.wall.get_object_names = lambda: []
        self.assertEqual(self.backend.readback(keys), dict.fromkeys(keys))
        self.writes.clear()
        with self.assertRaisesRegex(ValueError, 'boundary'):
            self.backend.apply_plan(plan, lambda: self.assertTrue(self.backend.connected))
        self.assertEqual(self.writes, [])

    def test_recovery_requires_a_real_baseline_and_verified_single_change(self):
        plan = compile_transaction_plan({}, {'recovery': dict(symptom='stagnation', current_residual=.1,
                                                             proposed_changes={'urf_pressure': 1.0})})
        factors = Setting({}, self.writes)
        self.sdk.settings.solution = NS(controls=NS(under_relaxation=factors))
        for bad in (None, True, float('nan'), float('inf'), -1, 1.1):
            factors.value = {'pressure': bad}
            self.assertIsNone(self.backend.readback(['urf_pressure'])['urf_pressure'])
            with self.assertRaises(ValueError):
                self.backend.apply_plan(plan, lambda: self.assertTrue(self.backend.connected))
        self.assertEqual(self.writes, [])
        factors.value = {'pressure': .3}
        factors.set_state = lambda change: factors.value.update(pressure=True)
        with self.assertRaisesRegex(ValueError, 'Relaxation readback mismatch'):
            self.backend.apply_plan(plan, lambda: self.assertTrue(self.backend.connected))

    def test_recovery_rejects_a_collateral_change_even_when_true_compares_equal_to_one(self):
        plan = compile_transaction_plan({}, {'recovery': dict(symptom='stagnation', current_residual=.1,
                                                             proposed_changes={'urf_pressure': .2})})
        factors = Setting({'pressure': .3, 'mom': 1.}, self.writes)
        self.sdk.settings.solution = NS(controls=NS(under_relaxation=factors))
        factors.set_state = lambda change: factors.value.update(change, mom=True)
        with self.assertRaisesRegex(ValueError, 'Relaxation readback mismatch'):
            self.backend.apply_plan(plan, lambda: self.assertTrue(self.backend.connected))

    def test_topology_does_not_collapse_conflicting_or_missing_zone_names(self):
        setup = self.sdk.settings.setup
        setup.cell_zone_conditions = NS(get_state=lambda: {'fluid': {'core': {}}}, fluid=Group(core={}))
        setup.boundary_conditions = NS(get_state=lambda: {'wall': {'skin': {}}, 'velocity_inlet': {'skin': {}}},
                                       wall=Group(skin={}), velocity_inlet=Group(skin={}))
        with self.assertRaisesRegex(ValueError, 'topology'):
            self.backend.readback(['boundary_zones'])
        setup.boundary_conditions.get_state = lambda: {'wall': {'skin': {}}}
        setup.cell_zone_conditions.fluid.clear()
        with self.assertRaisesRegex(ValueError, 'topology'):
            self.backend.readback(['cell_zones'])

    def test_fake_reload_does_not_certify_missing_nonfinite_or_contradictory_values(self):
        for value in ('null', 'NaN', 'true', '9.0'):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as tmp:
                backend = FakeFluentBackend()
                backend.connect()
                case, data = backend.save_case_data(Path(tmp))
                data.write_text('{"kind":"fake-dat","fields":{"velocity_mean":' + value + '}}', encoding='utf-8')
                result = backend.reload_case_data(case, data, check=lambda: self.assertTrue(backend.connected))
                self.assertFalse(result['reloaded'] or result['finite_ok'])
                self.assertNotIn('solution_available', backend.read_state())

    def test_fake_does_not_apply_later_operations_after_revocation(self):
        backend = FakeFluentBackend(initial_state={'energy_enabled': True, 'iterations': 2})
        backend.connect()
        plan = compile_transaction_plan({}, {'energy_enabled': False, 'iterations': 5})

        def check():
            if not backend.read_state()['energy_enabled']:
                raise PermissionError('revoked')

        with self.assertRaisesRegex(PermissionError, 'revoked'):
            backend.apply_plan(plan, check)
        self.assertEqual(backend.read_state(), {'energy_enabled': False, 'iterations': 2})

class BoundaryInventory(unittest.TestCase):
    def read(self, state, objects, cells=('liquid',), sdk=False):
        def collection(names):
            return NS(get_object_names=lambda: list(names))

        if sdk:
            try:
                from ansys.fluent.core.generated.v242.solver.settings import boundary_conditions
            except ImportError:
                self.skipTest("v242 SDK unavailable")
            boundary = boundary_conditions()
            object.__setattr__(boundary, 'is_active', lambda: True)
            for key, value in dict(objects, get_state=lambda: state).items():
                object.__setattr__(boundary, key, value)
        else:
            boundary = NS(get_state=lambda: state, **objects)
        setup = NS(boundary_conditions=boundary, cell_zone_conditions=NS(
            get_state=lambda: dict(fluid=dict.fromkeys(cells)), fluid=collection(cells)))
        return PyFluentBackend._read_zone_topology(NS(settings=NS(setup=setup)), fluid_only=True)

    def test_sdk_groups(self):
        for key in ('non_reflecting_bc', 'perforated_wall', 'settings'):
            with self.subTest(key=key):
                self.assertEqual(self.read({key: {'enabled': True}}, {}, sdk=True)['boundary_zones'], {})

    def test_full_inventory(self):
        actual = self.read(dict(settings={'a': 1}, wall={'a': {}, 'b': {}}, pressure_outlet={'out': {}}),
                           dict(wall=NS(get_object_names=lambda: ['a', 'b']),
                                pressure_outlet=NS(get_object_names=lambda: ['out'])), sdk=True)
        self.assertEqual(actual['boundary_zones'], {'a': 'wall', 'b': 'wall', 'out': 'pressure-outlet'})

    def test_impostor(self):
        with self.assertRaises(ValueError):
            self.read({'settings': {'a': {}}}, dict(settings=NS()), sdk=True)

    def test_unknown(self):
        for attrs in ({}, {'misc': NS()}):
            with self.assertRaises(ValueError):
                self.read({'misc': {'a': {}}}, attrs)

    def test_broken_collection(self):
        from unittest.mock import Mock
        for obj in [NS(), NS(get_object_names=Mock(side_effect=ValueError))]:
            with self.assertRaises(ValueError):
                self.read(dict(wall={'a': {}}), dict(wall=obj))

    def test_sdk_named_object_without_enumerator(self):
        try:
            from ansys.fluent.core.generated.v242.solver.settings import wall
        except ImportError:
            self.skipTest("v242 SDK unavailable")
        collection = wall()
        object.__setattr__(collection, 'get_object_names', None)
        with self.assertRaises(ValueError):
            self.read(dict(wall={'boundary': {}}), dict(wall=collection), sdk=True)

    def test_invalid_names(self):
        for names in ([''], ['a', 'a'], ['a'], ['a', 'c']):
            with self.subTest(names=names), self.assertRaises(ValueError):
                self.read(dict(wall=dict.fromkeys([''] if names == [''] else ['a', 'b'])),
                          dict(wall=NS(get_object_names=lambda: names)))
        same = NS(get_object_names=lambda: ['a'])
        with self.assertRaises(ValueError):
            self.read(dict(wall={'a': {}}, symmetry={'a': {}}), dict(wall=same, symmetry=same))

    def test_missing_fluid(self):
        with self.assertRaises(ValueError):
            self.read({}, {}, ())

    def test_simple_inventory(self):
        self.assertEqual(self.read(dict(wall={'a': {}}, interior={'i': {}}),
                                   dict(wall=NS(get_object_names=lambda: ['a']))),
                         dict(cell_zones=['liquid'], boundary_zones={'a': 'wall'}))
