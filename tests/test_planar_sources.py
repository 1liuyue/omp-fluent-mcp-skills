"""Planar mesh accounting, source-template restrictions and qualification failures."""
import hashlib
import importlib.util
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests._regional_fixtures import build_planar_project as build, planar_slice_inputs as inputs
from omp_platform.meshing.gmsh_planar import generate
from omp_platform.meshing.planar import PlanarRecipe, _parameters
from omp_platform.post.regional_reference import compare, validate_reference
from omp_platform.project import check_project, init_project_run, ProjectError
from omp_platform.store import RunStore
from omp_platform.tx import compile_transaction_plan
from omp_platform.tx.simulation_spec import normalize_project
from omp_platform.tx.udf import library_name, render_sources, source_definition, validated_hooks, verify_reload
from pyfluent_mcp_compat.server import OmpMcpServer


def normalized(raw):
    src = dict(dimension=2, kind='mesh', coord_unit='m', rel_path='inputs/geometry/example.msh', sha256='0'*64,
               planar_depth=dict(value=1.,unit='m',confirmed=True,origin='unit depth'))
    return normalize_project(dict(raw, source=src, mesh_profile='cht-solid-fluid'))[0]


class ControlledSources(unittest.TestCase):
    def test_drag_has_one_derivative_per_active_axis_and_requires_a_quantitative_reference(self):
        raw, cfg, ref = inputs('drag')
        spec = normalized(raw)
        laws = dict(cfg['sources'],energy_regions=[])
        content, hooks = render_sources(spec, laws)
        self.assertEqual(set(hooks['stream']), {'x-momentum','y-momentum'})
        self.assertIn(b'dS[eqn] = -10000.0;', content)
        self.assertNotIn(b'C_W(', content)
        spec['udf'] = laws
        report = dict(regions={'stream':dict(volume_m3=.00016)}, source_power_w={'stream':0.},
                      boundaries={'feed':dict(mass_flow_kg_s=.2,temperature_k=300.),
                                  'exit':dict(mass_flow_kg_s=-.2,temperature_k=300.)}, observables={'dp':1.,'out':300.})
        self.assertFalse(compare(spec,ref,report)['stream:drag_pressure_pa']['ok'])
        with self.assertRaisesRegex(ValueError,'pressure-drop'):
            validate_reference(spec,dict(ref,pressure_drop_pa={}))
        spec['source']['dimension'] = 3
        self.assertIn(b'C_W(',render_sources(spec,laws)[0])

    def test_only_signed_frozen_thermal_sources_can_be_rendered(self):
        raw, cfg, _ = inputs('quad')
        raw['sources']['sink'] = dict(kind='energy',region='hot',power_density_w_m3=-250.)
        spec = normalized(raw)
        with patch('omp_platform.tx.udf.compiler_probe',return_value=dict(status='ok', dependencies={'compiler':'b'*64})):
            spec['udf'], content = source_definition(spec,cfg['sources'])
        self.assertIn(b'return 24750.0;',content)
        self.assertEqual(validated_hooks(spec),{'hot-cells':{'energy':'omp_0_energy'}})
        spec['sources']['heater']['power_density_w_m3'] += 1
        with self.assertRaisesRegex(ValueError,'template_mismatch'):
            validated_hooks(spec)
        for law in [dict(energy_regions=['base']),dict(drag_kg_m3_s={'hot':1.}),dict(energy_regions=['hot','hot'])]:
            with self.assertRaises(ValueError):
                source_definition(spec,law)

    def test_udf_requires_strong_explicit_approval(self):
        with TemporaryDirectory() as tmp:
            store = RunStore(Path(tmp)/'run')
            store.init_run(decision='Check independent source permissions')
            for method, actions in [('oob-cli',['solve','qualify','udf']), ('oob-tty',['solve','qualify'])]:
                grant = store.propose_grant(scope='write-approved',allow_actions=actions)
                store.approve_grant_oob(nonce=grant['challenge_nonce'],grantor='test',approval_method=method)
                result = OmpMcpServer._require_authorized_write(store,required_action='udf',tool_name='connect')
                self.assertEqual(result['error_code'],'permission_denied')
                store.revoke_active_grant()

    def test_replay_rejects_library_drift_and_missing_reopened_hook(self):
        raw, cfg, _ = inputs('quad')
        spec = normalized(raw)
        digest = lambda data: hashlib.sha256(data).hexdigest()
        deps = {'fluent24.2.0/src/udf/scons_builtin.bat':digest(b'builtin'),
                'fluent24.2.0/src/udf/sconstruct.udf':digest(b'build')}
        with patch('omp_platform.tx.udf.compiler_probe',return_value=dict(status='ok', dependencies=deps)):
            spec['udf'], content = source_definition(spec,cfg['sources'])
        lib = library_name(spec)
        with TemporaryDirectory() as tmp:
            project = Path(tmp)
            run = project/'runs'/'case'
            work = run/'_fluent_cwd'
            work.mkdir(parents=True)
            path = project/spec['udf']['rel_path']
            path.parent.mkdir(parents=True)
            path.write_bytes(content)
            (work/'omp_sources.c').write_bytes(content)
            (run/'compile.trn').write_bytes(b'Copy omp_sources.c\nDone.')
            (run/'udf-load.trn').write_bytes(b'omp_0_energy\n')
            binaries = {}
            for variant in ('2ddp_host','2ddp_node'):
                dll = work/lib/'win64'/variant/'libudf.dll'
                dll.parent.mkdir(parents=True)
                dll.write_bytes(variant.encode())
                (dll.parent/'scons.bat').write_bytes(b'builtin')
                (dll.parent/'SConstruct').write_bytes(b'build')
                (dll.parent/'omp_sources.c').write_bytes(content)
                binaries[variant] = digest(variant.encode())
            build_info = dict(source_sha256=digest(content), dependencies=spec['udf']['dependencies'], library=lib,
                              log='compile.trn',log_sha256=digest(b'Copy omp_sources.c\nDone.'),binaries=binaries,
                              load_log_sha256=digest(b'omp_0_energy\n'))
            settings = {'hot-cells.energy.udf':'omp_0_energy::'+lib, 'hot-cells.energy.option':'udf',
                        'hot-cells.energy.count':1}
            methods = dict(udf_build=build_info,udf_fresh_session=True,regional_settings=settings,
                           settings_audit=[dict(phase='post_model_setup',observed_setup=settings),
                                           dict(phase='final_reload',observed_setup={})])
            with self.assertRaisesRegex(ValueError,'hook_drift'):
                verify_reload(run,spec,methods)
            methods['settings_audit'][-1]['observed_setup'] = {**settings,'hot-cells.energy.count':2}
            with self.assertRaisesRegex(ValueError,'hook_drift'):
                verify_reload(run,spec,methods)
            methods['settings_audit'][-1]['observed_setup'] = settings
            verify_reload(run,spec,methods)
            launcher = dll.parent/'scons.bat'
            launcher.write_bytes(b'other')
            with self.assertRaisesRegex(ValueError,'udf_build_input_changed:2ddp_node:scons.bat'):
                verify_reload(run,spec,methods)
            launcher.write_bytes(b'builtin')
            dll.write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError,'library_evidence_changed'):
                verify_reload(run,spec,methods)


@unittest.skipUnless(importlib.util.find_spec('gmsh'),'meshing extra unavailable')
class Planar(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def generate(self,key,edit):
        raw,cfg,_ = inputs(key)
        edit(cfg)
        return generate(_parameters(PlanarRecipe.model_validate(cfg),normalized(raw)),self.root/'grid.msh')

    def test_cutout_and_refined_cartesian_grid_retain_signed_area_and_contact(self):
        def cut(cfg):
            cfg['regions']['hot']['subtract'] = [dict(box_m=[.002,.001,.004,.002])]
        result = self.generate('quad',cut)
        self.assertAlmostEqual(result['regions']['hot']['area_m2'],.000038)
        self.assertAlmostEqual(result['boundary_lengths']['joint-b']['mesh_m'],.01)
        self.assertGreater(result['cell_count'],320)

    def test_curved_cut_preserves_mesh_area_and_boundary_length(self):
        def cut(cfg):
            cfg['regions']['hot']['subtract'] = [dict(center_m=[.005,.002],radius_m=.001)]
            cfg['tolerance'] = .01
        result = self.generate('tri',cut)
        self.assertAlmostEqual(result['regions']['hot']['area_m2'],.00004-math.pi*1e-6,delta=1e-7)
        self.assertAlmostEqual(result['boundary_lengths']['shell']['mesh_m'],.018+.002*math.pi,delta=1.e-4)

    def test_overlap_ambiguity_budget_and_disconnection_rejected(self):
        for edit, cause in [(lambda cfg: cfg['regions']['base']['add'][0].update(box_m=[0,.003,.01,.008]),'overlapping'),
                            (lambda cfg: cfg['selectors']['sink'].append(dict(box_m=[0,.008,.01,.008])),'ambiguous'),
                            (lambda cfg: cfg.update(max_cells=8),'budget'),
                            (lambda cfg: cfg['regions']['hot'].update(subtract=[dict(box_m=[.002,0,.004,.004])]),'disconnected')]:
            with self.subTest(cause=cause), self.assertRaisesRegex(ValueError,cause):
                self.generate('quad', edit)
            self.assertFalse((self.root/'grid.msh').exists())

    def test_source_manifest_and_plan_reject_tool_drift_and_source_edits(self):
        prompt = self.root/'prompt.txt'
        prompt.write_text('Planar benchmark')
        with patch('omp_platform.tx.udf.compiler_probe',return_value=dict(status='ok', dependencies={'compiler':'b'*64})):
            project, receipt = build(self.root,'quad',prompt)
            self.assertEqual(receipt['native_quality'],'pending')
            run = init_project_run(project,decision='freeze',run_id='heat')
            self.assertIn('udf',run['required_actions'])
            spec = RunStore(project/'runs/heat').verify_spec_snapshot_integrity()['spec']
            plan = compile_transaction_plan(spec,{'solve_spec':True},registered_source=str(project/spec['source']['rel_path']))
            self.assertEqual(plan.ops[1].params['udf']['hooks'],{'hot-cells':{'energy':'omp_0_energy'}})
            with patch('omp_platform.tx.udf.compiler_probe',return_value=dict(status='unavailable')):
                with self.assertRaises((ProjectError,ValueError)):
                    check_project(project)
            path = project/spec['udf']['rel_path']
            path.write_bytes(b'changed')
            with self.assertRaises((ProjectError,ValueError)):
                check_project(project)
