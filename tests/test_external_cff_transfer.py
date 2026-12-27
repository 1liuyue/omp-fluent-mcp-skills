"""Small synthetic CFF files for adversarial checks of the read-only transfer path."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import h5py

from omp_platform.post.cff_pair import validate_pair
from scripts.verify_transfer import freeze, inspect_input, run, score


class ExternalCffTransfer(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.case = self.base / 'fixture.cas.h5'
        self.data = self.base / 'fixture.dat.h5'
        self.item = dict(kind='pair', id='z', group='multi', path=self.data.name)
        self.manifest = self.base / 'samples.json'
        self.manifest.write_text(json.dumps([self.item]))
        self.threads = [f'(39 (1 fluid "zone a" {p})())'.encode() for p in (3, 1, 2)]
        with h5py.File(self.case, 'w') as f, h5py.File(self.data, 'w') as g:
            for key in ('Solver', 'Version', 'Origin'):
                f['settings/' + key] = g['settings/' + key] = [b'fixture']
            g['settings/Case File'] = [self.case.name.encode()]
            f['settings/Thread Variables'] = [b'\n'.join(self.threads)]
            mesh = f.create_group('meshes/1')
            mesh.attrs.update(dimension=2, cellCount=4)
            mesh['nodes/coords/1'] = [[0., 0.], [1., 1.]]
            for key, vals in dict(name=[b'zone a'], id=[1], minId=[1], maxId=[4]).items():
                mesh['cells/zoneTopology/' + key] = vals
            for name in ('SV_P', 'SV_U', 'SV_V'):
                self.shard(g, 1, name, 1, [1., 2., 3., 4.])
            self.shard(g, 2, 'SV_VOF', 1, [.1, .2, .3])
            self.shard(g, 2, 'SV_VOF', 4, [.4])
            self.shard(g, 3, 'SV_VOF', 1, [.9])
            self.shard(g, 3, 'SV_VOF', 2, [.8, .7, .6])

    @staticmethod
    def shard(g, phase, name, start, values):
        ds = g.create_dataset(f'results/1/phase-{phase}/cells/{name}/{start}', data=values)
        ds.attrs.update(minId=start, maxId=start + len(values) - 1)

    def inspect(self):
        return validate_pair(self.case, self.data, inspect_regions=True)

    def test_global_cell_alignment_and_single_phase_restart_boundary(self):
        row = self.inspect()
        self.assertEqual(row['region_counts'], dict(fluid=1, solid=0))
        self.assertEqual(row['phase_count'], 3)
        self.assertEqual(row['phase_fields']['phase-2'], ['SV_VOF'])
        with self.assertRaisesRegex(ValueError, 'multiphase_restart'):
            validate_pair(self.case, self.data)
        freeze(self.base)
        run(self.base, self.manifest)
        self.assertTrue(score(self.base, {'z': dict(dimension=2, phase_count=3)})['passed'])
        for d, n in ((3, 3), (2, 2)):
            counts = score(self.base, {'z': dict(dimension=d, phase_count=n)})['groups']['multi']
            self.assertEqual(counts['false_accepts'], 1)

    def test_same_zone_same_phase_and_missing_thread_rejected(self):
        for threads in (self.threads * 2, self.threads[:2],
                        self.threads[:2] + [b'(39 (1 solid "zone a" 2)())']):
            with h5py.File(self.case, 'r+') as f:
                del f['settings/Thread Variables']
                f['settings/Thread Variables'] = [b'\n'.join(threads)]
            with self.assertRaisesRegex(ValueError, 'cell_thread'):
                self.inspect()

    def test_invalid_fraction_or_missing_cell(self):
        name = 'results/1/phase-3/cells/SV_VOF/2'
        for value, reason in ((.75, 'volume_fraction_sum'), (-.1, 'fraction_bounds'),
                              (float('nan'), 'nonfinite_phase_field')):
            with h5py.File(self.data, 'r+') as f:
                f[name][0] = value
            with self.assertRaisesRegex(ValueError, reason):
                self.inspect()
        with h5py.File(self.data, 'r+') as f:
            del f[name]
        with self.assertRaisesRegex(ValueError, 'missing_fluid_cells'):
            self.inspect()

    def test_missing_fraction_partial_sparse_phase_unknown(self):
        with h5py.File(self.data, 'r+') as f:
            del f['results/1/phase-3/cells/SV_VOF']
        self.assertEqual(self.inspect()['unverified_fields'], ['phase_volume_fractions'])
        with h5py.File(self.data, 'r+') as f:
            del f['results/1/phase-2']
        with self.assertRaisesRegex(ValueError, 'invalid_phase_sequence'):
            self.inspect()

    def test_secondary_velocity_incomplete_and_nonfinite(self):
        with h5py.File(self.data, 'r+') as f:
            self.shard(f, 2, 'SV_U', 1, [1.] * 4)
        with self.assertRaisesRegex(ValueError, 'incomplete_phase_velocity'):
            self.inspect()
        with h5py.File(self.data, 'r+') as f:
            self.shard(f, 2, 'SV_V', 1, [float('inf')] * 4)
        with self.assertRaisesRegex(ValueError, 'nonfinite_phase_field'):
            self.inspect()

    def test_auxiliary_turbulence_field_overlap_and_nonfinite(self):
        with h5py.File(self.data, 'r+') as f:
            self.shard(f, 1, 'SV_O', 1, [float('nan')] * 4)
        with self.assertRaisesRegex(ValueError, 'nonfinite_phase_field'):
            self.inspect()
        with h5py.File(self.data, 'r+') as f:
            self.shard(f, 1, 'SV_O', 2, [1.] * 2)
        with self.assertRaisesRegex(ValueError, 'overlapping'):
            self.inspect()

    def test_species_identity_is_separate_from_finite_fractions(self):
        with h5py.File(self.data, 'r+') as f:
            self.shard(f, 1, 'SV_Y', 1, [[.25, .75]] * 4)
        freeze(self.base)
        self.assertEqual(self.inspect()['unverified_fields'], ['phase-1:species_order'])
        self.assertEqual(run(self.base, self.manifest)[0]['outcome'], 'partial')
        expected = dict(dimension=2, phase_count=3)
        self.assertFalse(score(self.base, {'z': expected})['passed'])
        expected.update(unverified_fields=['phase-1:species_order'])
        counts = score(self.base, {'z': expected})['groups']['multi']
        self.assertEqual((counts['accepted'], counts['partial']), (0, 1))
        for vector, reason in (([.1, .2], 'species_sum'), ([-.1, 1.1], 'fraction_bounds'),
                               ([float('inf'), 0.], 'nonfinite_phase_field')):
            with h5py.File(self.data, 'r+') as f:
                f['results/1/phase-1/cells/SV_Y/1'][2] = vector
            with self.assertRaisesRegex(ValueError, reason):
                self.inspect()

    def test_origin_version_missing_and_contradictory_case_reference(self):
        for key in ('Version', 'Origin', 'Solver'):
            with h5py.File(self.data, 'r+') as f:
                f['settings/' + key][0] = b'unknown'
            self.assertEqual(inspect_input(self.base, self.item)['outcome'], 'unknown')
            with h5py.File(self.data, 'r+') as f:
                f['settings/' + key][0] = b'fixture'
        with h5py.File(self.data, 'r+') as f:
            del f['settings/Case File']
        row = inspect_input(self.base, self.item)
        self.assertEqual((row['outcome'], row['reason']), ('unknown', 'missing_case_reference'))
        with h5py.File(self.data, 'r+') as f:
            f['settings/Case File'] = [b'other.cas.h5']
        row = inspect_input(self.base, self.item)
        self.assertEqual((row['outcome'], row['reason']), ('rejected', 'Data references a different Case'))

    def test_ambiguous_or_empty_reference_cannot_identify_a_different_case(self):
        for names in ([b''], [b'  '], [self.case.name.encode(), b'other.cas.h5']):
            with h5py.File(self.data, 'r+') as f:
                del f['settings/Case File']
                f['settings/Case File'] = names
            with self.assertRaisesRegex(ValueError, 'invalid_case_reference'):
                self.inspect()

    def test_external_link_does_not_supply_a_field(self):
        with h5py.File(self.data, 'r+') as f:
            f['results/1/phase-2/cells/SV_T'] = h5py.ExternalLink('other.h5', '/temperature')
        with self.assertRaisesRegex(ValueError, 'indirect_cff_link'):
            self.inspect()

    def test_one_complete_shard_without_id_attributes_and_invalid_secondary_temperature(self):
        with h5py.File(self.data, 'r+') as f:
            shard = f['results/1/phase-1/cells/SV_P/1']
            del shard.attrs['minId'], shard.attrs['maxId']
        self.assertEqual(self.inspect()['cell_count'], 4)
        with h5py.File(self.data, 'r+') as f:
            self.shard(f, 2, 'SV_T', 1, [260., 255., 0., 270.])
        with self.assertRaisesRegex(ValueError, 'invalid_phase_temperature'):
            self.inspect()
