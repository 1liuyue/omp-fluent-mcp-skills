"""Tests for v5 architecture upgrades (stages A, B, C from red/blue adversarial review)."""
from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from omp_fluent_mcp.cli import main as cli_main
from omp_platform.jobs.supervision import renewing, workstation_slot
from omp_platform.post.cff_reader import read_cff_face_field_slices
from omp_platform.project import init_project, init_project_run, register_input_file
from omp_platform.store import RunStore, RunStoreError
from omp_platform.tx.simulation_spec import normalize_project
from omp_platform.tx.spec_upgrade import upgrade_v2_to_v3
from omp_platform.viz.renderer import execute_paraview_batch_render
from pyfluent_mcp_compat.settings_contract import RecordedSettingsSchema


class V5ArchitectureUpgradesTests(unittest.TestCase):
    def test_progress_driven_renewing_stops_on_stall(self) -> None:
        class _FakeStore:
            def __init__(self) -> None:
                self.beats = 0

            def heartbeat(self, worker: str) -> None:
                self.beats += 1

        store = _FakeStore()
        with renewing(store, "w-1", interval_s=0.03, stall_timeout_s=0.08) as lease:
            time.sleep(0.20)
            self.assertTrue(lease.stalled)
        beats_after_stall = store.beats
        self.assertLessEqual(beats_after_stall, 3)

    def test_workstation_slot_supports_multi_slot_concurrency(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch("tempfile.gettempdir", return_value=tmp):
            with workstation_slot(max_slots=2) as s0:
                self.assertEqual(s0, 0)
                with workstation_slot(max_slots=2) as s1:
                    self.assertEqual(s1, 1)
                    with self.assertRaisesRegex(RunStoreError, "workstation_busy"):
                        with workstation_slot(max_slots=2):
                            pass

    def test_read_cff_face_field_slices_reads_only_overlapping_shards(self) -> None:
        import h5py

        with tempfile.TemporaryDirectory() as tmp:
            dat = Path(tmp) / "sample.dat.h5"
            with h5py.File(dat, "w") as hf:
                grp = hf.create_group("results/1/phase-1/faces/SV_HEAT_FLUX")
                d1 = grp.create_dataset("1", data=np.array([1.0, 2.0, 3.0, 4.0], dtype=np.float64))
                d1.attrs["minId"] = 1
                d1.attrs["maxId"] = 4
                d2 = grp.create_dataset("2", data=np.array([10.0, 20.0, 30.0], dtype=np.float64))
                d2.attrs["minId"] = 7
                d2.attrs["maxId"] = 9

            sliced = read_cff_face_field_slices(
                dat,
                "SV_HEAT_FLUX",
                {"wall_a": slice(1, 3), "wall_b": slice(5, 8)},
            )
            np.testing.assert_allclose(sliced["wall_a"], [2.0, 3.0])
            # index 5 has no shard (gap between maxId=4 and minId=7) -> must remain NaN, never 0
            self.assertTrue(np.isnan(sliced["wall_b"][0]))
            np.testing.assert_allclose(sliced["wall_b"][1:], [10.0, 20.0])

    def test_cli_grant_approve_study_approves_multiple_runs_independently(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_dirs: list[Path] = []
            for idx in range(2):
                proj = Path(init_project(root, f"study-p{idx}", title=f"P{idx}")["project_dir"])
                prompt = root / f"p{idx}.txt"
                prompt.write_text("study prompt", encoding="utf-8")
                register_input_file(proj, prompt, category="prompts")
                spec = {
                    "regime": {"energy": False, "turbulent": False},
                    "fluid": {"density_kg_m3": 1.2, "viscosity_pa_s": 1.8e-5},
                }
                (proj / "project.json").write_text(json.dumps(spec), encoding="utf-8")
                run = init_project_run(proj, decision=f"point {idx}", run_id=f"r-{idx}")
                run_dirs.append(Path(run["run_dir"]))

            rc = cli_main(
                [
                    "grant",
                    "approve-study",
                    "--run-dir",
                    str(run_dirs[0]),
                    "--run-dir",
                    str(run_dirs[1]),
                    "--actions",
                    "solve,qualify",
                    "--grantor",
                    "lead-eng",
                ]
            )
            self.assertEqual(rc, 0)
            for rd in run_dirs:
                active = RunStore(rd).get_active_grant()
                self.assertIsNotNone(active)
                self.assertEqual(active["grantor"], "lead-eng")
                self.assertEqual(sorted(active["allow_actions"]), ["qualify", "solve"])

    def test_upgrade_v2_to_v3_and_recorded_settings_schema(self) -> None:
        v2 = {
            "schema_version": 2,
            "source": {
                "kind": "mesh",
                "rel_path": "inputs/geometry/duct.msh.h5",
                "sha256": "a" * 64,
                "dimension": 3,
                "coord_unit": "m",
            },
            "physics": {"time_mode": "steady", "solver": "pressure-based", "turbulence": "laminar", "energy": False},
            "material": {"name": "air", "density_kg_m3": 1.2, "viscosity_pa_s": 1.8e-5},
            "boundaries": {
                "inlet": {"kind": "velocity-inlet", "zone": "in", "velocity_m_s": 1.0},
                "outlet": {"kind": "pressure-outlet", "zone": "out", "gauge_pressure": {"value": 0.0, "unit": "Pa", "origin": "test", "confirmed": True}},
                "wall": {"kind": "wall", "zone": "wall"},
            },
            "acceptance": {"mass_balance_rel_tol": 1e-3},
            "resources": {"max_cores": 2, "max_ram_gb": 4.0, "max_wall_seconds": 600, "min_free_disk_gb": 1.0},
            "confirmed": True,
            "origin": "unit-test",
        }
        v3 = upgrade_v2_to_v3(v2, region_zone="fluid-core")
        self.assertEqual(v3["schema_version"], 3)
        self.assertEqual(v3["regions"]["fluid"]["zone"], "fluid-core")
        v3["physics"]["gravity_m_s2"] = [0.0, -9.81, 0.0]
        norm, _ = normalize_project(v3)
        self.assertEqual(norm["physics"]["gravity_m_s2"], [0.0, -9.81, 0.0])

        # Invalid zero gravity vector must fail validation
        bad_g = json.loads(json.dumps(v3))
        bad_g["physics"]["gravity_m_s2"] = [0.0, 0.0, 0.0]
        with self.assertRaisesRegex(ValueError, "gravity_m_s2"):
            normalize_project(bad_g)

        # RecordedSettingsSchema contract validator catches drift
        schema = RecordedSettingsSchema.from_dict(
            {
                "product_version": "24.2.0",
                "service_pack": 0,
                "pyfluent_version": "0.45.1",
                "nodes": {
                    "setup.models.energy.enabled": {"value_type": "bool"},
                    "setup.materials.fluid.viscosity.option": {
                        "value_type": "choice",
                        "allowed_values": ["constant", "piecewise-linear"],
                    },
                },
            }
        )
        schema.validate_write("setup.models.energy.enabled", True)
        schema.validate_write("setup.materials.fluid.viscosity.option", "piecewise-linear")
        with self.assertRaisesRegex(ValueError, "settings_schema_unknown_path"):
            schema.validate_write("setup.nonexistent", 1)
        with self.assertRaisesRegex(ValueError, "settings_schema_invalid_choice"):
            schema.validate_write("setup.materials.fluid.viscosity.option", "polynomial")

    def test_execute_paraview_batch_render_honest_unavailable_and_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            case = root / "case.cas.h5"
            case.write_bytes(b"cas")
            with mock.patch("shutil.which", return_value=None), mock.patch("omp_fluent_mcp.config.load_config") as mcfg:
                mcfg.return_value = mock.MagicMock(pvpython=None)
                res = execute_paraview_batch_render(
                    run_dir=root / "run-1",
                    figure_id="fig-pv",
                    case_path=case,
                    field_name="SV_T",
                )
            self.assertEqual(res["status"], "unavailable")
            self.assertEqual(res["reason"], "paraview_unavailable")

            fake_pv = root / "pvpython.exe"
            fake_pv.write_bytes(b"bin")
            run_dir = root / "run-2"

            def _fake_subproc(cmd, **kwargs):
                out_png = run_dir / "result" / "figures" / "fig-pv.png"
                out_png.write_bytes(b"\x89PNG\r\n\x1a\nfake-png-bytes")
                return mock.MagicMock(returncode=0, stderr="")

            with mock.patch("subprocess.run", side_effect=_fake_subproc):
                ok = execute_paraview_batch_render(
                    run_dir=run_dir,
                    figure_id="fig-pv",
                    case_path=case,
                    field_name="SV_T",
                    pvpython=fake_pv,
                )
            self.assertEqual(ok["status"], "rendered")
            self.assertEqual(ok["backend"], "paraview")
            self.assertTrue(Path(ok["image_path"]).is_file())
            self.assertEqual(len(ok["image_sha256"]), 64)


if __name__ == "__main__":
    unittest.main()
