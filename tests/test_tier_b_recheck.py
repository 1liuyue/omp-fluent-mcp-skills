import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import h5py

from demo import pyfluent_cases
from omp_platform.store import sha256_file
from omp_platform.verdicts import Verdict


class TestOfflineRecheck(unittest.TestCase):
    def test_missing_evidence_and_wrong_species_flux(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(pyfluent_cases, 'LIVE_RUN_ROOT', Path(temp)):
            missing = pyfluent_cases.verify_existing_runs()
            self.assertEqual(missing['overall_verdict'], Verdict.UNKNOWN.value)
            cid = '04-species-transport'
            run = Path(temp) / cid
            final = run / 'solve' / 'final'
            final.mkdir(parents=True)
            case, data = final / 'species.cas.h5', final / 'species.dat.h5'
            with h5py.File(case, 'w') as f:
                mesh = f.create_group('meshes/1')
                mesh.attrs.update(cellCount=3, dimension=2)
                mesh['nodes/coords/1'] = [[0., 0.], [1., 1.]]
                mesh['cells/zoneTopology/minId'] = [1]
                for key in ('Version', 'Origin', 'Solver'):
                    f['settings/' + key] = [b'test']
                f.create_dataset('meshes/1/cells/zoneTopology/maxId', data=[3])
                f['settings/Rampant Variables'] = [
                    b'(mixture-template mixture (chemical-formula . #f) (species (names h2o o2 n2)))'
                ]
            with h5py.File(data, 'w') as f:
                for key in ('Version', 'Origin', 'Solver'):
                    f['settings/' + key] = [b'test']
                f['settings/Case File'] = [case.name.encode()]
                for field in ('SV_U', 'SV_V', 'SV_P'):
                    f['results/1/phase-1/cells/' + field + '/1'] = [1., 2., 3.]
                f.create_dataset('results/1/phase-1/cells/SV_Y/1', data=[[1., 0., 0.], [.5, .115, .385], [0., .23, .77]])
            receipt = {
                'case_id': cid,
                'mesh_stats': {'n_cells': 3},
                'tracked_species': 'h2o',
                'artifacts': {
                    'cas_h5': case.name,
                    'dat_h5': data.name,
                    'cas_sha256': sha256_file(case),
                    'dat_sha256': sha256_file(data),
                },
                'mass_balance': {'mf_air_inlet_kg_s': 1., 'mf_fuel_inlet_kg_s': 1., 'mf_outlet_kg_s': -2.},
                'species_balance': {'y_air_inlet': 0., 'y_fuel_inlet': 1., 'y_outlet_massavg': .8, 'pass': True},
            }

            def check():
                (run / 'summary.json').write_text(json.dumps(receipt), encoding='utf-8')
                return pyfluent_cases.verify_existing_runs()['cases'][cid]

            self.assertEqual(check()['verdict'], Verdict.FAIL.value)
            receipt['species_balance']['y_outlet_massavg'] = .5
            self.assertEqual(check()['verdict'], Verdict.EVIDENCE_COMPLETE.value)
            with patch.dict(receipt['mesh_stats'], {'n_cells': 4}):
                self.assertEqual(check()['reason'], 'cell_count_mismatch')
            with patch.dict(receipt['artifacts'], {'cas_h5': '../species.cas.h5'}):
                self.assertEqual(check()['verdict'], Verdict.UNKNOWN.value)
            with patch.dict(receipt, {'tracked_species': 'unknown'}):
                self.assertEqual(check()['verdict'], Verdict.UNKNOWN.value)
            for section, key in (('mass_balance', 'mf_air_inlet_kg_s'),
                                 ('mass_balance', 'mf_fuel_inlet_kg_s'),
                                 ('mass_balance', 'mf_outlet_kg_s'),
                                 ('species_balance', 'y_air_inlet'),
                                 ('species_balance', 'y_fuel_inlet'),
                                 ('species_balance', 'y_outlet_massavg')):
                for bad in (True, None, 'NaN', '0.5', float('nan'), float('inf'), -float('inf'), []):
                    with self.subTest(key=key, bad=bad), patch.dict(receipt[section], {key: bad}):
                        self.assertEqual(check()['verdict'], Verdict.UNKNOWN.value)
            for section, key in (('species_balance', 'y_fuel_inlet'), ('mass_balance', 'mf_outlet_kg_s')):
                with patch.dict(receipt[section]):
                    del receipt[section][key]
                    self.assertEqual(check()['verdict'], Verdict.UNKNOWN.value)
            with patch.dict(receipt['mass_balance'], {'mf_outlet_kg_s': -1.}), \
                    patch.dict(receipt['species_balance'], {'y_outlet_massavg': 0.}):
                del receipt['mass_balance']['mf_fuel_inlet_kg_s']
                self.assertEqual(check()['verdict'], Verdict.UNKNOWN.value)
            with patch.dict(receipt['species_balance'], {'y_air_inlet': -.5, 'y_fuel_inlet': 1.5}):
                self.assertEqual(check()['verdict'], Verdict.UNKNOWN.value)
            with patch.dict(receipt['mass_balance'], {'mf_fuel_inlet_kg_s': 0., 'mf_outlet_kg_s': -1.}):
                self.assertEqual(check()['verdict'], Verdict.UNKNOWN.value)
            with patch.dict(receipt['mass_balance'], {'mf_outlet_kg_s': -1.7}):
                self.assertEqual(check()['verdict'], Verdict.FAIL.value)
            with patch.dict(receipt['mass_balance'], {'mf_auxiliary': 'invalid'}):
                self.assertEqual(check()['verdict'], Verdict.UNKNOWN.value)
            with h5py.File(data, 'r+') as f:
                f['results/1/phase-1/cells/SV_Y/1'][1, 1] = float('nan')
            receipt['artifacts']['dat_sha256'] = sha256_file(data)
            self.assertEqual(check()['verdict'], Verdict.UNKNOWN.value)
            with h5py.File(data, 'r+') as f:
                f['results/1/phase-1/cells/SV_Y/1'][1, 1] = .115
                f['settings/Case File'][0] = b'other.cas.h5'
            receipt['artifacts']['dat_sha256'] = sha256_file(data)
            self.assertEqual(check()['verdict'], Verdict.UNKNOWN.value)
            del receipt['species_balance']['y_fuel_inlet']
            self.assertEqual(check()['verdict'], Verdict.UNKNOWN.value)
            data.write_bytes(b'changed')
            self.assertEqual(check()['reason'], 'dat_hash_mismatch')

    def test_unreadable_or_empty_evidence_never_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cid = pyfluent_cases.CASE_ORDER[0]
            final = root / cid / 'solve/final'
            final.mkdir(parents=True)
            summary = root / cid / 'summary.json'
            cas, dat = final / 'sample.cas.h5', final / 'sample.dat.h5'
            for path in (cas, dat):
                with h5py.File(path, 'w'):
                    pass
            ref = dict(cas_h5=cas.name, dat_h5=dat.name, cas_sha256=sha256_file(cas), dat_sha256=sha256_file(dat))
            for content in ('{', 'null', json.dumps(dict(case_id=cid, artifacts=ref, mass_balance={'in':1., 'out':-1.}))):
                summary.write_text(content, encoding='utf-8')
                report = pyfluent_cases.verify_existing_runs(root)
                self.assertEqual(report['cases'][cid]['verdict'], Verdict.UNKNOWN.value)
                self.assertEqual(len(report['cases']), len(pyfluent_cases.CASE_ORDER))
