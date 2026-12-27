"""Transfer protocol controls. Fixtures are public and do not count as held-out data."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts.transfer_protocol import batch, digest, parse, receipts, seal
from scripts.verify_transfer import freeze, inspect_input, run, score
from tests.test_phase2_generality import matrix, raw


class BlindTransfer(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.first = self.base / 'first'
        self.next = self.base / 'next'
        freeze(self.first)
        freeze(self.next)
        self.manifest, self.answers = matrix(self.base)
        self.items = batch(self.manifest)[1]
        self.sample = self.base / self.items[0]['path']

    def test_commit_before_attempt_reveal_after_completion(self):
        commitment = seal(self.manifest, self.answers)
        key = digest(commitment)
        run(self.first, self.manifest, commitment=commitment)
        report = score(self.first, self.answers, seal_sha256=key)
        self.assertTrue(report['passed'] and report['sealed'] and report['first_attempt'])
        with self.assertRaisesRegex(ValueError, 'commitment_mismatch'):
            score(self.first, self.answers)
        changed = dict(self.answers, g0v0={'reject': 'other'})
        with self.assertRaisesRegex(ValueError, 'commitment_mismatch'):
            score(self.first, changed, seal_sha256=key)
        with self.assertRaises(FileExistsError):
            run(self.next, self.manifest, commitment=commitment)
        with self.assertRaisesRegex(ValueError, 'retest_commitment_changed'):
            run(self.next, self.manifest, retest_of=self.first)
        run(self.next, self.manifest, commitment=commitment, retest_of=self.first)
        second = score(self.next, self.answers, seal_sha256=key)
        self.assertTrue(second['passed'])
        self.assertFalse(second['first_attempt'])
        self.assertEqual(receipts(self.next)[0]['retest_of'], digest(receipts(self.first)[0]))

    def test_renaming_reordering_and_reformatting_cannot_reset_first_attempt(self):
        run(self.first, self.manifest, commitment=seal(self.manifest, self.answers))
        self.items[0]['id'] = 'moved'
        self.answers['moved'] = self.answers.pop('g0v0')
        self.manifest.write_text(json.dumps(self.items[::-1]))
        self.sample.write_bytes(self.sample.read_bytes() + b'\n')
        with self.assertRaises(FileExistsError):
            run(self.next, self.manifest, commitment=seal(self.manifest, self.answers))

    def test_changed_bytes_under_same_name(self):
        commitment = seal(self.manifest, self.answers)
        run(self.first, self.manifest)
        self.sample.write_bytes(self.sample.read_bytes() + b' ')
        with self.assertRaisesRegex(ValueError, 'changed_sealed_inputs'):
            run(self.next, self.manifest, commitment=commitment)
        with self.assertRaisesRegex(ValueError, 'retest_inputs_changed'):
            run(self.next, self.manifest, retest_of=self.first)
        self.assertFalse((self.next / 'started.json').exists())

    def test_mid_run_changes_leave_interrupted_evidence(self):
        def unstable(root, item):
            row = inspect_input(root, item)
            if item['id'] == self.items[0]['id']:
                self.sample.write_bytes(self.sample.read_bytes() + b' ')
            return row

        with patch('scripts.verify_transfer.inspect_input', side_effect=unstable):
            with self.assertRaisesRegex(ValueError, 'attempt_inputs_changed'):
                run(self.first, self.manifest, commitment=seal(self.manifest, self.answers))
        self.assertTrue((self.first / 'started.json').exists())
        self.assertFalse((self.first / 'completed.json').exists())
        with self.assertRaises(FileExistsError):
            run(self.next, self.manifest, commitment=seal(self.manifest, self.answers))

    def test_changed_or_truncated_attempt_cannot_be_retested(self):
        run(self.first, self.manifest)
        path = self.first / 'attempts.jsonl'
        lines = path.read_bytes().splitlines(keepends=True)
        for bad in (lines[:-1], lines + lines[:1], lines[::-1]):
            path.write_bytes(b''.join(bad))
            with self.assertRaisesRegex(ValueError, 'incomplete_or_changed'):
                run(self.next, self.manifest, retest_of=self.first)

    def test_repeated_inputs_and_path_escape(self):
        other = self.base / self.items[1]['path']
        other.write_text(json.dumps(parse(self.sample.read_bytes()), indent=5, sort_keys=True))
        with self.assertRaisesRegex(ValueError, 'duplicate_or_unidentified'):
            seal(self.manifest, self.answers)
        for name in ('../outside.json', r'..\outside.json', str(other.resolve()), ' '):
            self.manifest.write_text(json.dumps([dict(self.items[0], path=name)]))
            with self.assertRaisesRegex(ValueError, 'invalid_or_duplicate'):
                batch(self.manifest)

    def test_strict_json_and_exact_negative_controls(self):
        self.manifest.write_text(json.dumps(self.items[:1]))
        for data, reason in [('{"x":{"n":2,"n":3}}', 'duplicate_json_field'),
                             ('{"x":NaN}', 'nonfinite_json_number'),
                             ('{"x":1e999}', 'nonfinite_json_number'),
                             ('{"x":-Infinity}', 'nonfinite_json_number')]:
            with self.subTest(data=data):
                with self.assertRaisesRegex(ValueError, reason):
                    parse(data)
                self.sample.write_text(data)
                self.assertEqual(inspect_input(self.base, self.items[0])['reason'], reason)
        with self.assertRaisesRegex(ValueError, 'answer_coverage'):
            seal(self.manifest, self.answers)
        with self.assertRaisesRegex(ValueError, 'invalid_expected'):
            seal(self.manifest, {'g0v0': 'rejected'})
        run(self.first, self.manifest)
        self.assertTrue(score(self.first, {'g0v0': {'reject': 'nonfinite_json_number'}})['passed'])
        self.assertFalse(score(self.first, {'g0v0': {'reject': 'another_fault'}})['passed'])

    def test_mesh_recipe_is_not_a_ready_solver_source(self):
        self.manifest.write_text(json.dumps(self.items[:1]))
        case = raw(6)
        self.sample.write_text(json.dumps(case))
        answers = {'g0v0': 'mesh_required'}
        locked = seal(self.manifest, answers)
        rows = run(self.first, self.manifest, commitment=locked)
        self.assertEqual(rows[0]['outcome'], 'mesh_required')
        group = score(self.first, answers, seal_sha256=digest(locked))['groups']['0']
        self.assertEqual((group['accepted'], group['partial']), (0, 1))
        case.pop('mesh')
        self.sample.write_text(json.dumps(case))
        self.assertEqual(inspect_input(self.base, self.items[0])['outcome'], 'rejected')
        self.sample.write_text(json.dumps(raw(1)))
        run(self.next, self.manifest)
        self.assertEqual(score(self.next, answers)['groups']['0']['false_accepts'], 1)

    def test_scoring_checks_group_order_and_frozen_implementation(self):
        run(self.first, self.manifest)
        completed = self.first / 'completed.json'
        receipt = parse(completed.read_bytes())
        trials = self.first / 'attempts.jsonl'
        rows = [parse(line) for line in trials.read_bytes().splitlines()]
        for change in (dict(group='replacement'), dict(kind='pair')):
            altered = [dict(rows[0], **change), *rows[1:]]
            trials.write_text(''.join(json.dumps(row) + '\n' for row in altered))
            completed.write_text(json.dumps(dict(receipt, results_sha256=digest(altered))))
            with self.assertRaisesRegex(ValueError, 'incomplete_or_changed_attempts'):
                receipts(self.first)
        trials.write_text(''.join(json.dumps(row) + '\n' for row in rows))
        completed.write_text(json.dumps(receipt))
        (self.first / 'freeze.json').write_text('{}')
        with self.assertRaisesRegex(ValueError, 'incomplete_or_changed_attempts'):
            score(self.first, self.answers)

    def test_unsealed_first_format_can_be_retested_but_never_backfilled_as_sealed(self):
        rows = run(self.first, self.manifest)
        for row in rows:
            del row['kind']
        old = parse((self.first / 'started.json').read_bytes())
        del old['inputs'], old['layout_sha256']
        (self.first / 'started.json').write_text(json.dumps(old))
        (self.first / 'attempts.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))
        (self.first / 'completed.json').write_text(json.dumps(dict(old, results_sha256=digest(rows))))
        with self.assertRaisesRegex(ValueError, 'retest_commitment_changed'):
            run(self.next, self.manifest, commitment=seal(self.manifest, self.answers), retest_of=self.first)
        run(self.next, self.manifest, retest_of=self.first)
        result = score(self.next, self.answers)
        self.assertTrue(result['passed'])
        self.assertFalse(result['first_attempt'] or result['sealed'])

    def test_invalid_commitment_does_not_consume_first_attempt(self):
        locked = seal(self.manifest, self.answers)
        with self.assertRaisesRegex(ValueError, 'invalid_commitment'):
            run(self.first, self.manifest, commitment=dict(locked, answer_sha256=None))
        self.assertFalse((self.first / 'started.json').exists())
        run(self.first, self.manifest, commitment=locked)
        self.assertTrue(score(self.first, self.answers, seal_sha256=digest(locked))['passed'])

    def test_missing_pair_is_never_a_correct_rejection(self):
        (self.base / 'x.dat.h5').write_bytes(b'unpaired')
        self.manifest.write_text(json.dumps([dict(id='x', group='g', path='x.dat.h5', kind='pair')]))
        run(self.first, self.manifest)
        self.assertFalse(score(self.first, {'x': {'reject': 'missing_paired_case'}})['passed'])
        (self.base / 'x.cas.h5').write_bytes(b'added')
        with self.assertRaisesRegex(ValueError, 'retest_inputs_changed'):
            run(self.next, self.manifest, retest_of=self.first)
