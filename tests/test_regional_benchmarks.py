from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

import numpy as np

from demo.regional_benchmarks import CASES, project_for, submit_batch
from omp_platform.post.regional_reference import compare, validate_reference
from pyfluent_mcp_compat.regional_qualification import thermal_scope
from demo.regional_runs import prepare
from omp_platform.store import RunStore
from omp_platform.tx.simulation_spec import normalize_project
from omp_platform.project import check_project, verify_inputs_integrity


class RegionalBenchmarks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.prompt = self.root/'request.txt'
        self.prompt.write_text('Regional heat balance regression')

    def project(self, key):
        project = project_for(self.root, key, self.prompt)
        return project, json.loads((project/'inputs/reference/expected.json').read_bytes())

    def test_batch_rejects_aliases_and_unapproved_runs_before_enqueue(self):
        project, _ = self.project('a')
        first, second = (Path(prepare(project)['run_dir']) for _ in range(2))
        with self.assertRaisesRegex(ValueError, 'distinct benchmark'):
            list(submit_batch([first, first/'..'/first.name]))
        with self.assertRaisesRegex(ValueError, 'Pending independent'):
            list(submit_batch([first, second]))
        for run in (first, second):
            store = RunStore(run)
            self.assertIsNone(store.get_active_grant())
            self.assertIsNone(store.get_kv('solve_job'))
            self.assertFalse(store.has_unresolved_transactions())

    def test_serialized_hexahedra_have_closed_shells_and_signed_volumes(self):
        for key in CASES:
            with self.subTest(key=key):
                project, ref = self.project(key)
                self.assertEqual(check_project(project)['route'], 'regional_solve')
                self.assertEqual(verify_inputs_integrity(project)['verdict'], 'EVIDENCE-COMPLETE')
                spec = json.loads((project/'project.json').read_bytes())
                lines = iter((project/spec['source']['rel_path']).read_text().splitlines())
                faces = []
                for line in lines:
                    if line.startswith('(10 (1 '):
                        points = np.array([list(map(float, row.split())) for row in iter(lines.__next__, '))')])
                    if line.startswith('(13 (') and line.endswith(' ('):
                        faces.extend([int(x, 16) for x in row.split()] for row in iter(lines.__next__, '))'))
                faces = np.asarray(faces)
                xyz = points[faces[:, :4]-1]
                normals = np.cross(xyz[:, 1]-xyz[:, 0], xyz[:, 3]-xyz[:, 0])
                inner = faces[:, 5] != 0
                ids = np.r_[faces[:, 4], faces[inner, 5]]-1
                inward = np.vstack([normals, -normals[inner]])
                centers = xyz.mean(axis=1)
                locations = np.vstack([centers, centers[inner]])
                self.assertEqual(len(np.bincount(ids)), spec['source']['cell_count'])
                np.testing.assert_equal(np.bincount(ids), 6)
                closure = np.zeros((spec['source']['cell_count'], 3))
                np.add.at(closure, ids, inward)
                np.testing.assert_allclose(closure, 0., atol=1.e-17)
                volumes = np.bincount(ids, weights=-np.einsum('ij,ij->i', locations, inward)/3)
                self.assertGreater(volumes.min(), 0.)
                self.assertAlmostEqual(volumes.sum(), sum(ref['volumes_m3'].values()), delta=1.e-14)
                self.assertAlmostEqual(volumes.min(), ref['cartesian_geometry']['min_cell_volume'], delta=1.e-16)

    def test_resistance_and_heater_references_are_independent_of_solver(self):
        _, a = self.project('a')
        self.assertAlmostEqual(a['duty_w']['bond-1-1'], .04*.008*25 / (.004/10 + .002 + .004/20))
        _, d = self.project('d')
        self.assertEqual(d['duty_w'], {'bond-1-1': .6, 'bond-2-1': 1.})

    def test_thermal_scope_ignores_labels_but_separates_topology_and_contact_features(self):
        project, ref = self.project('c')
        spec, _ = normalize_project(json.loads((project/'project.json').read_bytes()))
        scope = thermal_scope(spec, ['hex'])
        changed = deepcopy(spec)
        changed['region_bindings']['lower'] = 'different-mesh-label'
        changed['interfaces']['other'] = changed['interfaces'].pop('bond-1-1')
        changed['interface_bindings']['other'] = changed['interface_bindings'].pop('bond-1-1')
        self.assertEqual(scope, thermal_scope(changed, ['hex']))
        self.assertNotEqual(scope, thermal_scope(changed, ['tet']))
        changed['interfaces']['other']['contact_resistance_m2_k_w'] = 0.
        self.assertNotEqual(scope, thermal_scope(changed, ['hex']))
        changed['interface_bindings']['other']['connection'] = 'conformal'
        changed['interfaces']['other']['contact_resistance_m2_k_w'] = .001
        self.assertNotEqual(scope, thermal_scope(changed, ['hex']))
        for bad in (dict(ref, ordered_duty=[]), dict(ref, ordered_duty=['bond-1-1']*2),
                    dict(ref, areas_m2={}), dict(ref, source_w={}), dict(ref, abs_tol_w=float('inf'))):
            with self.assertRaises(ValueError):
                validate_reference(spec, bad)

    def test_wrong_split_and_circuit_direction_do_not_pass_on_global_balance(self):
        for key in ('b', 'c', 'e'):
            project, ref = self.project(key)
            spec, _ = normalize_project(json.loads((project/'project.json').read_bytes()))
            obs, ports = {}, {}
            report = dict(regions={k: dict(volume_m3=v) for k,v in ref['volumes_m3'].items()},
                          source_power_w=ref['source_w'], observables=obs, boundaries=ports,
                          interface_temperature_k={}, interfaces={})
            for i, (role, area) in enumerate(ref['areas_m2'].items()):
                q = -.04 if key=='b' else (.2-i*.1 if key=='c' else .1)
                obs[role] = q
                report['interfaces'][role] = dict(into_a_w=-q)
                report['interface_temperature_k'][role] = dict(area_a_m2=area)
            for name, stream in ref['streams'].items():
                t = stream['inlet_k']
                m = stream['mass_kg_s']
                q = .04 if key=='b' else (-.1 if name=='warm' else .1)
                tout = t + q / stream['capacity_w_k']
                obs[name+'-dp'], obs[name+'-tout'] = .1, tout
                ports[name+'-in'] = dict(mass_flow_kg_s=m, temperature_k=t)
                ports[name+'-out'] = dict(mass_flow_kg_s=-m, temperature_k=tout)
            heat = dict.fromkeys(ref['streams'], 0.)
            self.assertTrue(all(v['ok'] for v in compare(spec, ref, report, inlet_heat=heat).values()))
            if key == 'b':
                modified = deepcopy(spec)
                renamed = deepcopy(report)
                for label, binding in modified['bindings'].items():
                    if binding['zone'] in renamed['boundaries']:
                        renamed['boundaries']['zone-'+label] = renamed['boundaries'].pop(binding['zone'])
                        binding['zone'] = 'zone-'+label
                modified['metrics'] = {'measure-'+k:v for k,v in spec['metrics'].items()}
                renamed['observables'] = {'measure-'+k:v for k,v in obs.items()}
                self.assertTrue(all(v['ok'] for v in compare(modified,ref,renamed,inlet_heat=heat).values()))
                wrong = deepcopy(ref)
                wrong['streams']['stream']['capacity_w_k'] *= 2
                with self.assertRaisesRegex(ValueError, 'Inconsistent inlet reference'):
                    validate_reference(spec, wrong)
            if key == 'e':
                with self.assertRaisesRegex(ValueError, 'Missing inlet conduction'):
                    compare(spec, ref, report)
                # Equal counter-signed inlet conduction leaves the two enthalpy changes balanced
                # but makes them individually different from the heat transferred through the wall.
                heat = {'cool': -.002, 'warm': .002}
                for name, q in heat.items():
                    obs[name+'-tout'] += q / ref['streams'][name]['capacity_w_k']
                    ports[name+'-out']['temperature_k'] = obs[name+'-tout']
                legacy = dict(ref)
                legacy.pop('stream_basis')
                self.assertFalse(compare(spec, legacy, report)['bond-1-1:stream_heat_w']['ok'])
                self.assertTrue(all(v['ok'] for v in compare(spec, ref, report, inlet_heat=heat).values()))
                inverted = {name: -q for name, q in heat.items()}
                self.assertFalse(compare(spec, ref, report, inlet_heat=inverted)['bond-1-1:stream_heat_w']['ok'])
            if key == 'c':
                for role in ref['areas_m2']:
                    obs[role] = .3 - obs[role]
                    report['interfaces'][role]['into_a_w'] = -obs[role]
            elif key == 'b':
                obs['stream-dp'] = -.1
            else:
                for name, stream in ref['streams'].items():
                    obs[name+'-tout'] = 2*stream['inlet_k'] - obs[name+'-tout']
                    ports[name+'-out']['temperature_k'] = obs[name+'-tout']
            self.assertFalse(all(v['ok'] for v in compare(spec, ref, report, inlet_heat=heat).values()))
