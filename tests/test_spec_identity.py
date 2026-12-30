"""Frozen physical projection versions and independent source/zone binding checks."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from omp_platform.project import check_project, init_project_run
from omp_platform.spec_identity import binding_digest
from omp_platform.store import RunStore
from omp_platform.ir import compile_case_graph
from demo.pyfluent_cases import prepare_case_project


class FrozenIdentity(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_check_freeze_and_reopen_agree_for_single_and_multi_region_graphs(self):
        for case in ('01-mixing-elbow', '02-conjugate-heat-transfer'):
            with self.subTest(case=case):
                project = prepare_case_project(self.root, case)
                checked = check_project(project)
                created = init_project_run(project, decision='check snapshot identity')
                store = RunStore(created['run_dir'])
                reopened = store.verify_spec_snapshot_integrity()
                self.assertTrue(reopened['ok'] and reopened['anchored'], reopened)
                snapshot = json.loads((store.run_dir / 'input/spec-snapshot.json').read_bytes())
                self.assertEqual(snapshot['physical_projection_version'], 2)
                self.assertEqual(snapshot['binding_sha256'], binding_digest(snapshot['spec']))
                for row in (checked, created, reopened):
                    for field in ('physical_sha256', 'binding_sha256', 'physical_projection_version'):
                        self.assertEqual(row[field], snapshot[field])

    def reopen(self, payload):
        """Anchor the exact bytes under test so even internally inconsistent receipts reach validation."""
        with tempfile.TemporaryDirectory(dir=self.root) as folder:
            store = RunStore(folder)
            path = Path(folder) / 'input/spec-snapshot.json'
            path.parent.mkdir(parents=True, exist_ok=True)
            content = json.dumps(payload).encode()
            path.write_bytes(content)
            store.init_run(decision='replay', spec_sha256=payload['spec_sha256'],
                           snapshot_file_sha256=hashlib.sha256(content).hexdigest())
            result = store.verify_spec_snapshot_integrity()
            self.assertEqual(path.read_bytes(), content)
            return result

    def example(self):
        project = prepare_case_project(self.root, '01-mixing-elbow')
        raw = (project / 'project.json').read_bytes()
        return compile_case_graph(json.loads(raw))

    def test_archived_receipts_verify_only_the_recorded_json_projection(self):
        from omp_platform.spec_identity import canonical_digest, physical_intent
        for version in (2, 3):
            spec = dict(schema_version=version, bindings={"feed": {"zone": "input"}},
                        source=dict(dimension=3, sha256="a" * 64), figures=["contour_2d"])
            if version == 3:
                spec.update(region_bindings={"fluid": "channel"}, interface_bindings={})
            physical = dict(schema_version=version, source=dict(dimension=3))
            for old in (physical, dict(physical, figures=spec["figures"])):
                payload = dict(spec=spec, spec_sha256=canonical_digest(spec), physical_sha256=canonical_digest(old))
                result = self.reopen(payload)
                self.assertTrue(result["ok"], result)
                self.assertEqual(result["physical_projection_version"], 1)
                self.assertEqual(result["physical_sha256"], payload["physical_sha256"])
                self.assertIsNone(result["binding_sha256"])
                self.assertFalse(self.reopen(dict(payload, physical_sha256="0" * 64))["ok"])
            self.assertFalse(self.reopen(dict(payload, physical_projection_version=1))["ok"])
            with self.assertRaises(ValueError):
                physical_intent(spec)

    def test_retired_versions_are_rejected_even_with_an_anchored_digest(self):
        payload = self.example()
        for version in (1, 2, 3, True, 4.0):
            with self.subTest(version=version):
                payload["spec"]["schema_version"] = version
                result = self.reopen(payload)
                self.assertFalse(result["ok"])
                self.assertEqual(result["error_code"], "spec_snapshot_invalid")
                self.assertIsNone(result["spec"])

    def test_mixed_versions_and_inconsistent_hashes_fail_even_for_anchored_bytes(self):
        payload = self.example()
        for change in (dict(physical_projection_version=True), dict(physical_projection_version=2.0),
                       dict(physical_projection_version=99), dict(physical_projection_version=1),
                       dict(physical_sha256='0' * 64), dict(binding_sha256='0' * 64)):
            with self.subTest(change=change):
                result = self.reopen(dict(payload, **change))
                self.assertFalse(result['ok'])
                self.assertEqual(result['error_code'], 'spec_snapshot_invalid')
                self.assertIsNone(result['spec'])
        for field in ('binding_sha256', 'physical_projection_version', 'physical_sha256'):
            with self.subTest(missing=field):
                self.assertFalse(self.reopen({k: v for k, v in payload.items() if k != field})['ok'])

    def test_study_metadata_is_separate_from_applied_values_and_source_identity(self):
        payload = self.example()
        spec = payload['spec']
        spec['study_point'] = {'parent_id': 'study-1'}
        self.assertTrue(self.reopen(payload)['ok'])
        spec['source']['sha256'] = 'f' * 64
        self.assertFalse(self.reopen(payload)['ok'])
        payload['binding_sha256'] = binding_digest(spec)
        self.assertTrue(self.reopen(payload)['ok'])
        spec['characteristic_length']['value'] *= 2
        self.assertFalse(self.reopen(payload)['ok'])
