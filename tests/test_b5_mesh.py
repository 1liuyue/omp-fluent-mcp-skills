"""L2 adapter tests: real compiled operations, isolated Fluent SDK, no RunStore."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

from omp_platform.store import RunStoreError
from omp_platform.tx import PatchOp
from omp_platform.tx.spec_fields import MeshRecipe
from pyfluent_mcp_compat.backends.meshing import declarative_workflow, generate, quality_reports
from tests.test_execution_closure import LocalEndpoint


def _cad_plan():
    # Exercise the SDK boundary with a validated plan, independently of CAD planning.
    recipe = MeshRecipe.model_validate(dict(
        method="fluent-watertight-polyhexcore", profile="cht-solid-fluid",
        workflow_type="Watertight Geometry", max_cells=200000,
        workflow_tasks=[dict(task="Import Geometry", args=dict(FileName="$SOURCE_PATH"))]))
    params = dict(recipe=recipe.model_dump(exclude_none=True), source_path=str(Path("assembly.scdoc").absolute()),
                  regions=["fluid-fin", "solid-fin", "solid-tube-1"],
                  zones={"feed": "inlet", "exit": "outlet"},
                  kinds={"feed": "velocity-inlet", "exit": "pressure-outlet"})
    return SimpleNamespace(ops=[PatchOp("build_mesh", 0, params)])


class _AssemblyEndpoint(LocalEndpoint):
    topology = dict(cell_zones=['fluid-fin', 'solid-fin', 'solid-tube-1'],
                    boundary_zones={'inlet': 'velocity-inlet', 'outlet': 'pressure-outlet',
                                    'wall-fluid-outer': 'wall', 'wall-fin-outer': 'wall',
                                    'wall-inner-tube-1': 'wall', 'wall-tube-outer': 'wall'})

    def __init__(self, events):
        super().__init__()
        self.events = events
        self.finished, self.exit_error = True, False
        self.health_check = SimpleNamespace(is_serving=True)
        self.get_fluent_version = lambda: SimpleNamespace(value='24.2.0')
        self.application_runtime = SimpleNamespace(get_build_info=lambda: SimpleNamespace(build_id='fixture'))
        task = SimpleNamespace(Arguments=SimpleNamespace(set_state=events.append, get_state=lambda: {}),
                               Execute=lambda: events.append('execute'))
        self.workflow = SimpleNamespace(InitializeWorkflow=lambda **kw: events.append(kw),
                                        TaskObject={'Import Geometry': task})
        self.switch_to_solver = lambda: self
        self.transcript = SimpleNamespace(start=self.start, register_callback=self.register,
                                          unregister_callback=lambda callback: None, stop=lambda: None)
        mesh = SimpleNamespace(check_verbosity=SimpleNamespace(set_state=events.append),
                               check=lambda: self.report('minimum volume (m3): 1e-4\nminimum face area (m2): 1e-3\n'
                                                         ' Checking mesh.......\nDone.\n'),
                               quality=lambda: self.report('Minimum Orthogonal Quality = 0.5\nMaximum Aspect Ratio = 2\n'
                                                           'Minimum Expansion Ratio = 1\n'))
        self.settings = SimpleNamespace(mesh=mesh, file=SimpleNamespace(write_case=self.save))
        ranges = {'orthogonal-quality': [.5, 1.], 'cell-equiangle-skew': [.1, .4], 'aspect-ratio': [1., 2.]}
        fields = SimpleNamespace(range=lambda name, node_value: ranges[name])
        self.fields = SimpleNamespace(field_data=SimpleNamespace(scalar_fields=fields))

    def launch(self, **kwargs):
        self.events.append((kwargs['mode'], kwargs['processor_count']))
        return super().launch(**kwargs)

    def start(self, file_name, write_to_stdout):
        self.path = Path(file_name)

    def register(self, observe):
        self.observe = observe
        return observe

    def report(self, text):
        self.path.write_text(text)
        self.observe(text)

    def save(self, file_name):
        self.events.append(Path(file_name).name)


def meshing_sdk(launch):
    ansys, fluent, core = (ModuleType(k) for k in ('ansys', 'ansys.fluent', 'ansys.fluent.core'))
    ansys.fluent, fluent.core, core.launch_fluent = fluent, core, launch
    return patch.dict(sys.modules, {m.__name__: m for m in (ansys, fluent, core)})


class MeshAdapter(unittest.TestCase):
    def run_sdk(self, plan, control, endpoint):
        self.addCleanup(endpoint.close)
        with meshing_sdk(endpoint.launch), TemporaryDirectory() as root:
            return generate(plan, Path(root), control, lambda session: session.topology)

    def test_lost_authority_during_launch_allows_only_owned_session_cleanup(self):
        from omp_platform.meshing.execution import MeshControl

        events = []
        endpoint = _AssemblyEndpoint(events)
        endpoint.get_fluent_version = lambda: events.append('version') or SimpleNamespace(value='24.2.0')

        def guard():
            if endpoint.calls:
                raise RunStoreError('task_stopped')

        host = dict(product_version='24.2.0', build_id='fixture', profile_sha256='f'*64, pyfluent_version='test')
        with self.assertRaisesRegex(RunStoreError, 'task_stopped'):
            self.run_sdk(_cad_plan(), MeshControl(guard, host, 2, 60), endpoint)
        self.assertEqual(events, [('meshing', 2)])
        self.assertEqual(endpoint.proc.poll(), 0)

    def test_guard_loss_between_arguments_and_execution_blocks_next_write(self):
        plan = _cad_plan()
        calls = []
        task = SimpleNamespace(Arguments=SimpleNamespace(set_state=lambda args: calls.append('arguments'),
                                                        get_state=lambda: {}),
                               Execute=lambda: calls.append('execute'))
        workflow = SimpleNamespace(InitializeWorkflow=lambda **kwargs: calls.append('initialize'),
                                   TaskObject={'Import Geometry': task})

        def guard():
            if 'arguments' in calls:
                raise RunStoreError('execution_interval_closed')

        with self.assertRaisesRegex(RunStoreError, 'execution_interval_closed'):
            declarative_workflow(SimpleNamespace(workflow=workflow), plan.ops[0].params, guard, lambda *args: None)
        self.assertEqual(calls, ['initialize', 'arguments'])

    def test_revoked_during_verbosity_change_stops_diagnostic_and_reset_rpcs(self):
        events = []
        endpoint = _AssemblyEndpoint(events)
        endpoint.settings.mesh.quality = lambda: events.append('quality')

        def guard():
            if 2 in events:
                raise RunStoreError('execution_interval_closed')

        with TemporaryDirectory() as root, self.assertRaisesRegex(RunStoreError, 'execution_interval_closed'):
            quality_reports(endpoint, Path(root), guard=guard)
        self.assertEqual(events, [2])

    def test_same_plan_on_isolated_sdk_without_store(self):
        from omp_platform.meshing.execution import MeshControl

        plan = _cad_plan()
        host = dict(product_version='24.2.0', build_id='fixture', profile_sha256='f'*64, pyfluent_version='test')
        expected = [('meshing', 2), {'WorkflowType': 'Watertight Geometry'},
                    {'FileName': str(Path('assembly.scdoc').absolute())}, 'execute', 2, 0, 'volume.cas.h5']
        for _ in range(2):
            events = []
            endpoint = _AssemblyEndpoint(events)
            control = MeshControl(lambda: self.assertEqual(events, expected[:len(events)]),
                                  host=host, cores=2, timeout_s=60)
            result = self.run_sdk(plan, control, endpoint)
            self.assertEqual(events, expected)
            self.assertEqual(result['native_check']['minimum_volume'], .0001)
            self.assertEqual(result['native_quality']['max_skewness'], .4)
            self.assertEqual(result['host'], host)
            self.assertEqual(endpoint.proc.poll(), 0)
            result['host']['build_id'] = 'altered'
            self.assertEqual(control.host['build_id'], 'fixture')

class UncertainShutdown(unittest.TestCase):
    def test_close_exception_requires_reconciliation(self):
        from omp_platform.meshing.execution import MeshControl
        host = dict(product_version='24.2.0', build_id='fixture', profile_sha256='a'*64, pyfluent_version='test')
        endpoint = _AssemblyEndpoint([])
        self.addCleanup(endpoint.close)
        with meshing_sdk(endpoint.launch), TemporaryDirectory() as root, patch(
                'pyfluent_mcp_compat.backends.lifecycle.SessionLifetime.close', side_effect=OSError('private')):
            with self.assertRaisesRegex(SystemError, '^owned_mesh_exit_unconfirmed$'):
                generate(_cad_plan(), Path(root), MeshControl(lambda: None, host, 1, 60),
                         lambda session: session.topology)
