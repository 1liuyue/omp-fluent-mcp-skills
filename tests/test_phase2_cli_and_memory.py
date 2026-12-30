"""Regression tests for Phase 2 CLI commands, SP0 pitfall cards, and full-official demo recipes."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from demo.pyfluent_cases import prepare_case_project
from omp_platform.memory.store import MemoryStore
from omp_platform.project.manager import check_project, init_project, init_project_run, register_input_file

REPO = Path(__file__).resolve().parents[1]


class TestPhase2CliAndMemory(unittest.TestCase):
    def test_three_new_sp0_pitfall_cards_recall(self) -> None:
        mem = MemoryStore(REPO / "memory")
        hits_fmd = [item["id"] for item in mem.recall_pitfalls(error_text="ftm-wf-out-E:\\case\\.msh.h5 mpt_accept connection timed out", top_k=3)]
        self.assertIn("omp-public/pitfalls/PF-SP0-FTM-EMPTY-FMDFILENAME", hits_fmd)

        hits_axis = [item["id"] for item in mem.recall_pitfalls(error_text="final_readback_mismatch symmetry missing axis boundary", top_k=3)]
        self.assertIn("omp-public/pitfalls/PF-SP0-AXIS-AUTO-RENAME", hits_axis)

        hits_dead = [item["id"] for item in mem.recall_pitfalls(error_text="Missing or extraneous adjacency origin- zoneType 40", top_k=3)]
        self.assertIn("omp-public/pitfalls/PF-SP0-FTM-DEAD-ZONES-AND-UNITS", hits_dead)

    def test_cli_stop_task_blocks_solve_submit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            proj = prepare_case_project(root, "01-mixing-elbow")
            created = init_project_run(proj, decision="Phase 2 CLI test", run_id="cli-test-01")
            run_dir = Path(created["run_dir"])

            env = {**os.environ, "OMP_FLUENT_ALLOWED_ROOTS": str(root)}
            # 1. Emergency stop via omp-fluent stop-task
            p1 = subprocess.run(
                [sys.executable, "-m", "omp_fluent_mcp.cli", "stop-task", str(run_dir), "--scope", "task", "--reason", "cli_test_stop"],
                cwd=REPO,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p1.returncode, 0, p1.stderr)
            stopped = json.loads(p1.stdout)
            self.assertEqual(stopped["status"], "revoked")

            # 2. omp-fluent solve submit AFTER stop-task must be denied
            p2 = subprocess.run(
                [sys.executable, "-m", "omp_fluent_mcp.cli", "solve", "submit", str(run_dir), "--backend", "fake"],
                cwd=REPO,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(p2.returncode, 0)
            denied = json.loads(p2.stdout or p2.stderr)
            self.assertIn(denied.get("error_code"), {"task_stopped", "permission_denied", "RunStoreError"})

    def test_full_official_demo_recipes_validate_offline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            # 02 official L2 periodic Watertight mesh_spec.json & L3 14-region spec.json
            scdoc = root / "cht_fin_htc_new.scdoc"
            scdoc.write_bytes(b"synthetic-scdoc")
            p02_l2 = prepare_case_project(root, "02-conjugate-heat-transfer", official_file=scdoc, spec_filename="mesh_spec.json")
            chk02_l2 = check_project(p02_l2)
            self.assertEqual(chk02_l2["route"], "mesh_only")
            self.assertIn("mesh", chk02_l2["required_actions"])

            # 04 official gascomb.msh.gz 2D axisymmetric combustion spec.json
            msh = root / "gascomb.msh.gz"
            msh.write_bytes(b"synthetic-gz")
            p04 = prepare_case_project(root, "04-species-transport", official_file=msh)
            chk04 = check_project(p04)
            self.assertEqual(chk04["route"], "solve")
            self.assertEqual(chk04["required_actions"], ["solve", "qualify"])

            # 05 official catalytic_converter.dsco L2 mesh_spec.json
            dsco = root / "catalytic_converter.dsco"
            dsco.write_bytes(b"synthetic-dsco")
            p05_l2 = prepare_case_project(root, "05-catalytic-converter", official_file=dsco, spec_filename="mesh_spec.json")
            chk05_l2 = check_project(p05_l2)
            self.assertEqual(chk05_l2["route"], "mesh_only")
            self.assertIn("mesh", chk05_l2["required_actions"])

            # 06 official exhaust_system.fmd L2->L3 FTM spec.json
            # The public v4 solve starts from the Case produced by FTM.
            fmd = root / "exhaust_system.fmd"
            fmd.write_bytes(b"synthetic-fmd")
            with self.assertRaises(ValueError):
                prepare_case_project(root, "06-exhaust-system-ftm", official_file=fmd, slug="wrong-kind")
            case = root / "exhaust_system_ftm.cas.h5"
            case.write_bytes(b"synthetic-case")
            chk06 = check_project(prepare_case_project(root, "06-exhaust-system-ftm", official_file=case))
            self.assertEqual(chk06["route"], "solve")
            self.assertEqual(chk06["required_actions"], ["solve"])


import io
from contextlib import redirect_stdout
from unittest.mock import patch
from omp_fluent_mcp.cli import main
from omp_platform.store import sha256_file
from omp_platform.verdicts import Verdict
from pyfluent_mcp_compat.profile import capability_matrix, generate_profile
from pyfluent_mcp_compat.server import OmpMcpServer


class TestM0Capability(unittest.TestCase):
    def test_settings_discovery_is_offline_and_version_specific(self):
        server = OmpMcpServer(backend_mode='fake')
        root = 'settings.setup.boundary_conditions.velocity_inlet.*.momentum'
        def discover(path, **args):
            return server.call_tool('api_discover', dict(path=path, **args))
        self.assertEqual(discover(root, mode='meshing')['status'], 'unavailable')
        with patch.dict('sys.modules', {'ansys.fluent.core.generated.v242.solver.settings': None}):
            self.assertEqual(discover(root)['status'], 'unavailable')
        result = discover(root)
        if result['status'] == 'unavailable':
            self.skipTest('optional PyFluent generated schema not installed')
        self.assertFalse(result['runtime_verified'])
        self.assertIn('velocity', result['children'])
        self.assertIn(root + '.velocity_specification_method', discover(root, query='specification')['matches'])
        self.assertIn('value', discover(root + '.velocity')['children'])
        self.assertEqual(discover('settings.__dict__')['error_code'], 'unknown_setting')
        self.assertEqual(discover(root + '.velocity_magnitude')['error_code'], 'unknown_setting')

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
            self.assertEqual(res['error_code'], 'invalid_arguments')
            res = server.call_tool('api_discover', {'capabilities': True})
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

            def verify(*operations):
                args = ['profile', 'verify', '--lock-path', str(lock), '--expected-tools', str(tools)]
                for op in operations:
                    args.extend(['--require-operation', op])
                with redirect_stdout(io.StringIO()) as output:
                    rc = main(args)
                return rc, json.loads(output.getvalue())

            with patch('pyfluent_mcp_compat.profile._utc_now', return_value='2030-01-01T00:00:00Z'):
                generate_profile(root, expected_tools_path=tools, build_id='test-build')
            self.assertEqual(sha256_file(lock), receipt['profile_sha256'])
            self.assertEqual(available(2), ['load_mesh'])
            self.assertEqual(available(3), [])
            self.assertEqual(verify('2:load_mesh')[0], 0)
            rc, report = verify('2:load_mesh', '3:load_mesh')
            self.assertNotEqual(rc, 0)
            self.assertEqual(report['missing_operations'], ['3:load_mesh'])
            self.assertEqual(report['operation_evidence']['verified'], {'2:load_mesh': 'audit'})
            lock.write_bytes(lock.read_bytes() + b' ')
            self.assertEqual(available(2), [])
            rc, report = verify()
            self.assertEqual(rc, 0)
            self.assertEqual(report['scope'], 'profile_lock')
            self.assertEqual(report['operation_evidence']['reason'], 'profile_sha256_mismatch')
            rc, report = verify('2:load_mesh')
            self.assertNotEqual(rc, 0)
            self.assertEqual(report['verdict'], 'BLOCKED')
            self.assertEqual(report['reason'], 'sp0_revalidation_required')
            receipt['profile_sha256'] = sha256_file(lock)
            rows = receipt['operations']
            for invalid in ([], rows * 2, [dict(rows[0], dimension=2.0)], [dict(rows[0], readback_verified=False)],
                            [dict(rows[0], run_id=' ')], [dict(rows[0], operation='unknown')]):
                with self.subTest(invalid=invalid):
                    (root / 'operation-evidence.json').write_text(json.dumps(dict(receipt, operations=invalid)))
                    self.assertEqual(available(2), [])
                    self.assertNotEqual(verify('2:load_mesh')[0], 0)
            tools.write_text('{"changed":true}')
            self.assertEqual(verify('2:load_mesh')[1]['reason'], 'profile_hash_drift')


if __name__ == "__main__":
    unittest.main()
