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
                f.create_dataset('meshes/1/cells/zoneTopology/maxId', data=[3])
                f['settings/Rampant Variables'] = [
                    b'(mixture-template mixture (chemical-formula . #f) (species (names h2o o2 n2)))'
                ]
            with h5py.File(data, 'w') as f:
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
            del receipt['species_balance']['y_fuel_inlet']
            self.assertEqual(check()['verdict'], Verdict.UNKNOWN.value)
            data.write_bytes(b'changed')
            self.assertEqual(check()['reason'], 'dat_hash_mismatch')
