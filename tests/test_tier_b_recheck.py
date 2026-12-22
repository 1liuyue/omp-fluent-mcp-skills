import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import h5py

from demo import run_tier_b
from omp_platform.store import sha256_file
from omp_platform.verdicts import Verdict


class TestOfflineRecheck(unittest.TestCase):
    def test_missing_evidence_and_wrong_species_flux(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(run_tier_b, 'TIER_B_RUN_ROOT', Path(temp)):
            missing = run_tier_b.verify_existing_runs()
            self.assertEqual(missing['overall_verdict'], Verdict.UNKNOWN.value)
            cid = '02-mixing-elbow-species'
            run = Path(temp) / cid
            final = run / 'solve' / 'final'
            final.mkdir(parents=True)
            case, data = final / 'test.cas.h5', final / 'test.dat.h5'
            with h5py.File(case, 'w') as f:
                f.create_dataset('meshes/1/cells/zoneTopology/maxId', data=[3])
                f['settings/Rampant Variables'] = [b'(mixture-template mixture (chemical-formula . #f) (species (names n2 h2o)))']
            with h5py.File(data, 'w') as f:
                f.create_dataset('results/1/phase-1/cells/SV_Y/1', data=[[1., 0.], [.5, .5], [0., 1.]])
            receipt = {
                'case_id': cid, 'mesh_stats': {'n_cells': 3}, 'tracked_species': 'h2o',
                'artifacts': {'cas_h5': case.name, 'dat_h5': data.name,
                              'cas_sha256': sha256_file(case), 'dat_sha256': sha256_file(data)},
                'mass_balance': {'mf_cold_inlet_kg_s': 1., 'mf_hot_inlet_kg_s': 1., 'mf_outlet_kg_s': -2.},
                'species_balance': {'y0_cold_inlet': 0., 'y0_hot_inlet': 1., 'y0_outlet_massavg': .8, 'pass': True},
            }

            def check():
                (run / 'b02_summary.json').write_text(json.dumps(receipt), encoding='utf-8')
                return run_tier_b.verify_existing_runs()['cases'][cid]

            self.assertEqual(check()['verdict'], Verdict.FAIL.value)
            receipt['species_balance']['y0_outlet_massavg'] = .5
            self.assertEqual(check()['verdict'], Verdict.EVIDENCE_COMPLETE.value)
            del receipt['species_balance']['y0_hot_inlet']
            self.assertEqual(check()['verdict'], Verdict.UNKNOWN.value)
            data.write_bytes(b'changed')
            self.assertEqual(check()['reason'], 'dat_hash_mismatch')
