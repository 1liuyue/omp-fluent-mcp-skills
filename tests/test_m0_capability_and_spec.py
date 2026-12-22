"""M0 exit contract: honest capability matrix, typed SI spec, read-only ledger tools."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import h5py

from omp_platform.project import init_project, register_input_file
from omp_platform.store import RunStore, sha256_file

from omp_platform.tx.simulation_spec import SimulationSpec, normalize_project
from omp_platform.verdicts import Verdict
from pyfluent_mcp_compat.profile import capability_matrix, generate_profile
from pyfluent_mcp_compat.server import OmpMcpServer


def _v2_spec(**overrides):
    base = {
        "schema_version": 2,
        "source": {"kind": "mesh", "rel_path": "inputs/geometry/cells.msh.h5", "sha256": "a" * 64,
                   "dimension": 3, "coord_unit": "m"},
        "physics": {"time_mode": "steady", "solver": "pressure-based",
                    "turbulence": "laminar", "energy": False},
        "materials": {"air": {"name": "air", "density_kg_m3": 1.2, "viscosity_pa_s": 1.8e-5}},
        "regions": {"fluid": "air"},
        "boundaries": {"inlet": {"kind": "velocity-inlet", "zone": "inlet", "velocity_m_s": 2.0}},
        "characteristic_length": {"value": 250.0, "unit": "mm", "origin": "drawing",
                                  "confirmed": True},
        "acceptance": {"mass_balance_rel_tol": 0.001},
        "resources": {"max_cores": 4, "max_ram_gb": 16.0},
        "confirmed": True,
        "origin": "catalogued-test",
    }
    base.update(overrides)
    return base


class TestM0Capability(unittest.TestCase):
    def test_capability_matrix_never_claims_unverified(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / "profile-lock.json"
            matrix = capability_matrix(lock, dimension=3, mode="solver", backend_status="available")
            self.assertEqual(matrix["profile_status"], "profile_lock_missing")
            for row in matrix["operations"]:
                self.assertFalse(row["available"])
                self.assertIn(row["state"], {"declared_offline", "unavailable"})
            self.assertEqual(matrix["license_requires"], "PROBE_PASS")
            self.assertEqual(matrix["license_status"], Verdict.UNKNOWN.value)

    def test_no_tool_argument_can_mint_verification(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = OmpMcpServer(backend_mode="fake", allowed_roots=[tmp])
            res = server.call_tool("api_discover", {"capabilities": True, "verified": True})
            self.assertEqual(res["source"], "host_profile_receipts")
            self.assertTrue(all(not row["available"] for row in res["operations"]))


    def test_only_matching_live_receipt_qualifies(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, AWP_ROOT242=tmp), patch(
                'pyfluent_mcp_compat.profile._detect_pyfluent_version', return_value='0.44.0'):
            root = Path(tmp)
            tools = root / 'expected-tools.json'
            tools.write_text('{}')
            generate_profile(root, expected_tools_path=tools, build_id='test-build')
            lock = root / 'profile-lock.json'
            receipt = {'profile_sha256': sha256_file(lock), 'build_id': 'test-build', 'pyfluent_version': '0.44.0',
                       'operations': [{'operation': 'load_mesh', 'dimension': 2, 'mode': 'solver', 'live_solve': True,
                                       'readback_verified': True, 'tested_utc': '2026-01-01T00:00:00Z', 'run_id': 'audit'}]}
            (root / 'operation-evidence.json').write_text(json.dumps(receipt))

            def available(dim):
                result = capability_matrix(lock, dimension=dim, mode='solver', backend_status='available')
                return [r['operation'] for r in result['operations'] if r['available']]

            self.assertEqual(available(2), ['load_mesh'])
            self.assertEqual(available(3), [])
            lock.write_bytes(lock.read_bytes() + b' ')
            self.assertEqual(available(2), [])


class TestControlledLoad(unittest.TestCase):
    def test_registered_sources_and_equivalent_intent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            digests = set()
            for idx, kind in enumerate(('mesh', 'case')):
                project = Path(init_project(root, f'flow-{idx}')['project_dir'])
                name = f'port-{10 + idx}'
                fixture = root / ('in.msh.h5' if kind == 'mesh' else 'in.cas.h5')
                with h5py.File(fixture, 'w') as hf:
                    hf['meshes/1/nodes/coords/1'] = [[0., 0., 0.], [1., 1., 1.]]
                    hf['meshes/1/cells/zoneTopology/name'] = [b'fluid']
                    hf['meshes/1/faces/zoneTopology/name'] = [f'exit;{name}'.encode()]
                    hf['meshes/1/faces/zoneTopology/zoneType'] = [5, 10]
                entry = register_input_file(project, fixture)
                spec = _v2_spec()
                spec['source'].update(kind=kind, sha256=entry['sha256'], rel_path=entry['rel_path'])
                spec['boundaries']['inlet'].update(zone=name, zone_id=30 - idx)
                spec['boundaries']['out'] = {'kind': 'pressure-outlet', 'zone': 'exit', 'gauge_pressure': {
                    'value': 1 if idx else 1000, 'unit': 'kPa' if idx else 'Pa', 'origin': 'gauge', 'confirmed': True}}
                if idx:
                    spec['characteristic_length'].update(value=.25, unit='m')
                (project / 'project.json').write_text(json.dumps(spec))
                server = OmpMcpServer(backend_mode='fake', allowed_roots=[root])
                run = project / 'runs' / f'study-{idx}'
                args = {'run_dir': str(run)}
                created = server.call_tool('create_run', {**args, 'decision': 'load'})
                self.assertEqual(created['status'], 'ok', created)
                digests.add(created['physical_sha256'])
                for options in ({'dimension': 2}, {'cores': 5}, {'cores': True}, {'mode': 'meshing'}):
                    self.assertEqual(server.call_tool('connect', {**args, **options})['error_code'], 'invalid_session_config')
                self.assertEqual(server.call_tool('connect', {**args, 'cores': 2})['cores'], 2)
                server.call_tool('set_workflow_phase', {**args, 'layer': 'solve'})
                tx = {**args, 'patch': {'load_source': True}}
                preview = server.call_tool('cfd_transaction', {**tx, 'dry_run': True})
                self.assertEqual(preview['compiled_ops'][0]['op_type'], f'load_{kind}')
                tx.update(preview_sha256=preview['preview_sha256'], idempotency_key='load')
                self.assertEqual(server.call_tool('cfd_transaction', tx)['error_code'], 'permission_denied')
                store = RunStore(run)
                grant = store.propose_grant(scope='write-approved', allow_actions=['solve'])
                store.approve_grant_oob(nonce=grant['challenge_nonce'], grantor='test')
                loaded = server.call_tool('cfd_transaction', tx)
                self.assertEqual(loaded['status'], 'committed', loaded)
                self.assertEqual(loaded['readback']['boundary_zones'][name], 'velocity-inlet')
                self.assertEqual(store.list_artifacts(), [])
                bad = server.call_tool('cfd_transaction', {**tx, 'dry_run': True, 'patch': {
                    'load_source': True, 'source_path': str(fixture)}})
                self.assertEqual(bad['error_code'], 'invalid_patch')
                (project / entry['rel_path']).write_bytes(b'changed')
                self.assertEqual(server.call_tool('cfd_transaction', tx)['error_code'], 'input_drift')
            self.assertEqual(len(digests), 1)


class TestSimulationSpecV2(unittest.TestCase):
    def test_figure_style_is_frozen_but_does_not_change_physics(self):
        raw = _v2_spec(figures=['geometry_locator_sections'])
        style = dict(preset='sci-double-col', width_mm=183, font_size_pt=7, font_en='Arial', field_display='cell')
        effective, physics = normalize_project(dict(raw, figure_style=style))
        self.assertEqual(effective['figure_style'], style)
        self.assertEqual(physics, normalize_project(raw)[1])
        with self.assertRaises(ValueError):
            normalize_project(_v2_spec(figure_style=style))
        for invalid in (dict(width_mm=True), dict(width_mm=0), dict(font_size_pt=float('nan')),
                        dict(font_size_pt=4), dict(font_en='unknown'), dict(preset='unknown'),
                        dict(field_display='image_blur')):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                normalize_project(dict(raw, figure_style={**style, **invalid}))

    def test_mm_and_m_produce_the_same_effective_spec(self):
        si = normalize_project(_v2_spec(characteristic_length={"value": 0.25, "unit": "m",
                                                               "origin": "drawing", "confirmed": True}))[0]
        mm = normalize_project(_v2_spec())[0]
        self.assertEqual(si["operating_point"]["characteristic_length_m"], 0.25)
        self.assertEqual(mm["operating_point"]["characteristic_length_m"], 0.25)
        self.assertEqual(si["operating_point"], mm["operating_point"])

    def test_rejects_unconfirmed_ambiguous_and_duplicate_zones(self):
        for patch in (
            {"confirmed": False},
            {"characteristic_length": {"value": 1, "origin": "drawing", "confirmed": True}},
            {"characteristic_length": {"value": 1, "unit": "mm", "scale_on_read_mesh": True,
                                       "origin": "drawing", "confirmed": True}},
            {"characteristic_length": {"value": 1, "unit": "inch", "origin": "guess", "confirmed": True}},
            {"boundaries": {"inlet": {"kind": "velocity-inlet", "zone": "z", "velocity_m_s": 1},
                            "outlet": {"kind": "velocity-inlet", "zone": "z", "velocity_m_s": 1}}},
            {"physics": {"time_mode": "steady", "solver": "pressure-based",
                         "turbulence": "laminar", "energy": True}},
            {"regions": {"fluid": "unknown"}},
        ):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                SimulationSpec.model_validate(_v2_spec(**patch)).normalize()

    def test_legacy_project_json_still_normalizes(self):
        legacy = {"schema_version": 1, "fluid": {"density_kg_m3": 1.2, "viscosity_pa_s": 1.8e-5},
                  "regime": {"turbulent": True}, "operating_point": {"target_mass_flow_kg_s": 0.1}}
        effective, physical = normalize_project(legacy)
        self.assertEqual(effective, legacy)
        self.assertEqual(physical["regime"], legacy["regime"])
