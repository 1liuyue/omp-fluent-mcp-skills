"""Independent regressions for multiport STEP transfers, prism depth and pressure fits."""
import importlib.util
import math
from pathlib import Path
import tempfile
import unittest

import numpy as np

from omp_platform.geometry.pipe_ports import PortRequest, bind_caps, recognize_ports
from omp_platform.meshing.junction import mesh_junction
from omp_platform.meshing.prism_depth import _columns
from omp_platform.meshing.round_duct import sweep_pipe
from omp_platform.post.friction import compare_friction, friction_fit
from omp_platform.tx.execution_plan import freeze_schedule
from omp_platform.tx.spec_fields import Solution


def request(centers):
    return PortRequest(input_unit='mm', inlets=[dict(center_m=c, speed_m_s=i+1.) for i,c in enumerate(centers)],
                       outlets=dict(gauge_pressure_Pa=0.))


class PipeContracts(unittest.TestCase):
    def test_off_axis_equal_round_ends_match_hints_after_reordering(self):
        centers = [[.3, .4, .5], [.3, -.2, .5], [-.3, .4, .5], [-.3, 0., .5], [-.3, -.2, .5]]
        caps = [dict(centroid_m=c) for c in centers]
        req = request(centers[:2])
        ports = bind_caps(caps, req, outlet_count=3, tolerance_m=1e-6)
        self.assertEqual(ports, bind_caps(caps[::-1], req, outlet_count=3, tolerance_m=1e-6))
        self.assertEqual([ports[f'feed{i}']['speed_m_s'] for i in range(2)], [1.,2.])
        self.assertEqual(sum(v['kind']=='pressure-outlet' for v in ports.values()), 3)

    def test_unmatched_duplicate_or_unexpected_opening_never_becomes_outlet(self):
        a, b = [0.,0.,1.], [1.,0.,0.]
        caps = [dict(centroid_m=c) for c in (a,b,[4.,5.,6.])]
        for centers, count, tol in [([a,a],1,1e-6), ([a],1,1e-6), ([a,b],1,2.), ([[3.,1.,0.]],2,1e-6)]:
            with self.assertRaises(ValueError):
                bind_caps(caps, request(centers), outlet_count=count, tolerance_m=tol)
        for center in [[0.,1.], [0.,0.,math.nan], [0.,0.,math.inf]]:
            with self.assertRaises(ValueError):
                request([center])

    def test_prism_columns_preserve_shared_nodes_and_reject_incomplete_links(self):
        wedges = np.array([[1,2,3,4,5,6], [1,2,7,4,5,8], [4,5,6,9,10,11], [4,5,8,9,10,12]])
        columns = _columns(wedges, [1,2,3,7], 2)
        np.testing.assert_array_equal(columns, [[4,9],[5,10],[6,11],[8,12]])
        with self.assertRaises(ValueError):
            _columns(wedges[:-1], [1,2,3,7], 2)
        with self.assertRaises(ValueError):
            _columns(wedges, [1,2,3], 2)

    def test_sst_final_stage_requires_second_order_even_after_first_order_start(self):
        names = ['continuity','x-velocity','y-velocity','z-velocity','k','omega']
        initial = dict(iterations=90, discretization={'omega':'first-order-upwind'})
        solution = Solution(initialization='hybrid', stages=[initial,dict(iterations=100)])
        original = Solution(initialization='hybrid', stages=[dict(iterations=100)])
        self.assertEqual(freeze_schedule(original, names, 'sst-k-omega')['stages'][0]['discretization'], {})
        plan = freeze_schedule(solution, names, 'sst-k-omega')
        final = plan['stages'][-1]
        self.assertEqual(final['discretization']['omega'], 'second-order-upwind')
        self.assertEqual(final['discretization']['k'], 'second-order-upwind')
        self.assertEqual(set(final['monitor']['residual_limits']), set(names))
        with self.assertRaisesRegex(ValueError, 'second-order'):
            freeze_schedule(Solution(initialization='hybrid', stages=[initial]), names, 'sst-k-omega')

    def test_swept_mesh_ordering_cell_budget_and_pressure_zones(self):
        cfg = dict(diameter_m=.04, length_m=1., first_height_m=.0002, rings=11, sectors=16, step_m=.1,
                   taps_m=[.35,.5,.9], max_cells=4000)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)/'duct.msh'
            for update in [dict(taps_m=[.5,.5]),dict(taps_m=[1.]),dict(first_height_m=1.),dict(max_cells=8)]:
                with self.assertRaises(ValueError):
                    sweep_pipe(out, **(cfg|update))
                self.assertFalse(out.exists())
            grid = sweep_pipe(out, **cfg)
            self.assertAlmostEqual(grid['first_height_m']*sum(grid['growth']**k for k in range(11)),.016)
            self.assertEqual(grid['cell_count'], grid['hexahedra']+grid['core_prisms'])
            self.assertEqual(list(grid['taps_m'].values()), cfg['taps_m'])
            for name in grid['taps_m']:
                self.assertTrue(any('interior '+name+')' in line for line in out.read_text().splitlines()))

    def test_measured_bulk_signed_gradient_and_independent_error_bands(self):
        pos = dict(c=.8, a=.2, b=.4)
        p = dict(a=20., b=16., c=8.)
        args = dict(diameter_m=.1, area_m2=.01, density_kg_m3=1000., viscosity_pa_s=.001, mass_flow_kg_s=20.)
        fit = friction_fit(pos, p, **args)
        self.assertAlmostEqual(fit['bulk_m_s'],2.)
        self.assertAlmostEqual(fit['slope_pa_m'],-20.)
        self.assertAlmostEqual(fit['darcy_f'],.001)
        ref = dict(darcy_f=.00103, re_D=2e5, reported_experimental_error_pct=1.)
        gates = dict(relative_tol=.05,reynolds_tol=.001,min_r_squared=.999)
        result = compare_friction(fit,ref,**gates)
        self.assertTrue(result['within_tolerance'])
        self.assertFalse(result['within_reported_error'])
        for bad in [dict(ref,re_D=1e5), dict(ref,darcy_f=.002)]:
            self.assertFalse(compare_friction(fit,bad,**gates)['within_tolerance'])
        self.assertFalse(compare_friction(dict(fit,r_squared=.999),ref,**gates)['eligible'])
        for bad in [dict(a=0,b=1,c=2),dict(p,b=math.nan),dict(p,c=True),dict(b=0)]:
            with self.assertRaises(ValueError):
                friction_fit(pos,bad,**args)

    @unittest.skipUnless(importlib.util.find_spec('gmsh'), 'Gmsh unavailable')
    def test_step_plenum_rotated_mm_to_si_ligament_and_real_prism_coverage(self):
        import gmsh

        with tempfile.TemporaryDirectory() as tmp:
            step = Path(tmp)/'domain.step'
            gmsh.initialize(readConfigFiles=False, interruptible=False)
            try:
                gmsh.option.setNumber('General.Terminal',0)
                model = gmsh.model
                model.add('junction')
                occ = model.occ
                main = occ.addCylinder(0,0,0,60,0,0,22)
                pipes = [(3,occ.addCylinder(x,y,0,30,0,0,7)) for x in (-30,60) for y in (-10,10)]
                shapes,_ = occ.fuse([(3,main)],pipes)
                occ.rotate(shapes,0,0,0,0,0,1,math.pi/2)
                occ.synchronize()
                gmsh.write(str(step))
            finally:
                gmsh.finalize()
            req = request([[-.01,-.03,0.],[.01,-.03,0.]])
            with self.assertRaisesRegex(ValueError,'unit'):
                recognize_ports(step,req.model_copy(update=dict(input_unit='m')),outlet_count=2,tolerance_m=1e-6)
            controls = dict(outlet_count=2, tolerance_m=1e-6, layers=4, size_ratio=.26, growth=1.2,max_cells=80000)
            mesh = Path(tmp)/'mesh.msh'
            with self.assertRaisesRegex(ValueError,'clearance'):
                mesh_junction(mesh, step, req, first_height_m=.001, **controls)
            result = mesh_junction(mesh, step, req, first_height_m=.00003, rim_segments=28, **controls)
            from omp_platform.meshing.network_exterior import audit_network_exterior
            exterior = audit_network_exterior(mesh, result)
            self.assertEqual(set(result['rim_counts'].values()), {28})
            self.assertEqual(exterior['wall_faces']*4, result['prisms'])
            for port in exterior['port_areas'].values():
                self.assertAlmostEqual(port['relative_error'], 1 - math.sin(math.pi/14)/(math.pi/14))
            with self.assertRaisesRegex(ValueError, "mesh_counts"):
                audit_network_exterior(mesh, dict(result, cell_count=1))
            from copy import deepcopy
            wrong = deepcopy(result)
            wrong["geometry"]["ports"]["feed0"]["kind"] = "pressure-outlet"
            with self.assertRaisesRegex(ValueError, "boundary_role"):
                audit_network_exterior(mesh, wrong)
            shape = result['geometry']
            self.assertAlmostEqual(shape['volume_m3'], math.pi*(22**2*60+4*7**2*30)*1e-9)
            np.testing.assert_allclose(shape['ports']['feed0']['outward_normal'], [0.,-1.,0.], atol=1e-8)
            self.assertGreater(result['prisms'], 0)
            self.assertGreater(result['tets'], 0)
            self.assertEqual(len(result['layer_offsets_m']),4)
            self.assertFalse(gmsh.isInitialized())
            self.assertGreaterEqual(result['core_quality']['min_after'], result['core_quality']['min_before'])
            # A prior OCCT reader in SI can silently rescale the next mm writer by 1000.
            gmsh.initialize(readConfigFiles=False, interruptible=False)
            try:
                gmsh.option.setNumber('General.Terminal',0)
                second = Path(tmp)/'second.step'
                gmsh.model.occ.addCylinder(0,0,0,0,0,8,2)
                gmsh.model.occ.synchronize()
                gmsh.write(str(second))
            finally:
                gmsh.finalize()
            after = recognize_ports(second,request([[0.,0.,0.]]),outlet_count=1,tolerance_m=1e-6)
            self.assertAlmostEqual(after['ports']['exit0']['centroid_m'][2],.008)
            self.assertAlmostEqual(after['ports']['exit0']['diameter_m'],.004)

    def test_tetra_quality_distinguishes_flat_and_inverted_trials(self):
        from omp_platform.meshing.tetra_quality import volume_ratio
        nodes = np.array([[0,0,0],[1,0,0],[.5,math.sqrt(3)/2,0],[.5,math.sqrt(3)/6,math.sqrt(2/3)]])
        flat = nodes.copy()
        flat[-1,2] = .001
        ratios = volume_ratio(np.array([nodes,flat,nodes[[1,0,2,3]]]))
        self.assertAlmostEqual(ratios[0],1.)
        self.assertLess(ratios[1],.001)
        self.assertEqual(ratios[2],0.)

    def test_committed_answer_and_one_to_one_matching(self):
        from omp_platform.post.internal_reference import compare_geometry, committed
        truth = dict(volume_m3=.4, ports=[dict(role=role,center_m=[x,0.,0.],outward_unit_normal=[x,0.,0.],area_m2=.2)
                                         for role,x in [('outlet',1.),('inlet',-1.)]])
        ports = {name:dict(kind=kind,centroid_m=[x,0.,0.],outward_normal=[x,0.,0.],area_m2=.2)
                 for name,kind,x in [('in','velocity-inlet',-1.),('out','pressure-outlet',1.)]}
        geom = dict(ports=ports,volume_m3=.4)
        self.assertTrue(compare_geometry(geom,truth)['matches'])
        ports['in']['outward_normal'] = [1.,0.,0.]
        self.assertFalse(compare_geometry(geom,truth)['matches'])
        ports['in']['centroid_m'] = [1.,0.,0.]
        with self.assertRaisesRegex(ValueError,'one_to_one'):
            compare_geometry(geom,truth)
        with self.assertRaisesRegex(ValueError,'commitment'):
            committed(Path(__file__), '0'*64)

    def test_experiment_requires_full_qualified_series(self):
        from omp_platform.post.internal_reference import score_experiment
        def observation(re):
            return dict(run_id=str(re),stop='converged',wall_resolved=True,fit=dict(re_D=re,darcy_f=.02,r_squared=1.))

        first, second = observation(10000), observation(20000)
        ref = dict(source='independent measurements',
                   cases=[dict(re_D=re,darcy_f=.02,reported_experimental_error_pct=2.) for re in [10000,20000]])
        self.assertTrue(score_experiment([second,first],ref)['all_within_tolerance'])
        for missing in [[first], [first,first], [first,dict(second,wall_resolved=False)],
                        [first,dict(second,stop='iteration_limit')], [first,observation(10001)]]:
            with self.assertRaises(ValueError):
                score_experiment(missing,ref)

    def test_staged_run_freezes_taps_and_rejects_reuse(self):
        import importlib.util
        import json
        from omp_platform.store import RunStore
        file = Path(__file__).resolve().parents[1]/'scripts/prepare_internal_flow.py'
        loader = importlib.util.spec_from_file_location('flow_cli',file)
        mod = importlib.util.module_from_spec(loader)
        loader.loader.exec_module(mod)
        config = dict(
            passage=dict(kind='duct',diameter_m=.04,length_m=1.2,rings=10,sectors=16,step_m=.08,
                         taps_m=[.6,.8,1.0],speed_m_s=4.,gauge_pressure_pa=0.),
            density_kg_m3=998.,viscosity_pa_s=.001,intensity=.05,viscosity_ratio=10.,residual_limit=1e-4,
            iterations=100,courant_number=25.,first_height_m=.0003,target_p95=1.,max_refinements=2,max_cells=10000,
            resources=dict(max_cores=1,max_ram_gb=4.,max_wall_seconds=500,min_free_disk_gb=1.))
        with tempfile.TemporaryDirectory() as tmp:
            config_file, output = Path(tmp)/'sizing.json', Path(tmp)/'duct'
            config_file.write_text(json.dumps(config),encoding='utf-8')
            result = mod.prepare(config_file, output)
            store = RunStore(Path(result['run_dir']))
            spec = store.verify_spec_snapshot_integrity()['spec']
            self.assertEqual(spec['solution']['courant_number'],25.)
            self.assertEqual(set(spec['measurements']), {'tap0','tap1','tap2'})
            self.assertEqual(spec['physics']['turbulence'],'sst-k-omega')
            self.assertIsNone(store.get_active_grant())
            with self.assertRaises(ValueError):
                mod.prepare(config_file, output)
            with self.assertRaisesRegex(ValueError,'completed'):
                mod.prepare(config_file, Path(tmp)/'copy',parent=store.run_dir)

    def test_simple_control_write_readback_and_coupled_separation(self):
        from types import SimpleNamespace
        from pyfluent_mcp_compat.backends.steady import _stage_relaxation, check_controls
        relaxation = dict(pressure=.2,mom=.5,k=.5,omega=.5)
        fluid = SimpleNamespace(turbulence='sst-k-omega', time_mode='steady', energy=False, solver='pressure-based')
        plan = Solution(initialization='hybrid',coupling='SIMPLE',pseudo_time_method='off',
                        stages=[dict(iterations=100,relaxation=relaxation)])
        plan.stages[0].check_relaxation(plan,fluid)
        stage = plan.stages[0].model_dump()
        self.assertEqual(_stage_relaxation(stage),dict(under_relaxation=relaxation))
        initial = dict(relaxation=dict(under_relaxation={}))
        actual = dict(relaxation=dict(under_relaxation=relaxation.copy()),discretization={})
        check_controls(initial,actual,{},'stage',stage,True)
        actual['relaxation']['under_relaxation']['mom'] = .7
        with self.assertRaisesRegex(ValueError,'settings_drift'):
            check_controls(initial,actual,{},'stage',stage,True)
        with self.assertRaisesRegex(ValueError,'stage.relaxation'):
            plan.stages[0].check_relaxation(plan.model_copy(update=dict(coupling='Coupled')),fluid)
        with self.assertRaises(ValueError):
            Solution(initialization='hybrid',coupling='SIMPLE',stages=[dict(iterations=100,relaxation=dict(pressure=0.))])
