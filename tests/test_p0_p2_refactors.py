"""Regression tests for P0, P1, and P2 architectural refactors exposed by the 6 official PyFluent demos."""
from __future__ import annotations

from copy import deepcopy
import importlib.util
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from demo.pyfluent_cases import case_dir
from tests._demo_fixtures import load_synthetic_spec as load_case_spec, prepare_synthetic_project as prepare_case_project
from omp_fluent_mcp.study import command as study_command
from omp_platform.jobs.supervision import check_budget, estimate_admission_ram_gb, host_budget_advisory
from omp_platform.project import check_project, compute_required_actions, init_project_run, prepare_continuation_run
from omp_platform.security import OobAuthError, compute_approval_hmac
from omp_platform.store import RunStore, RunStoreError, sha256_file
from omp_platform.studies.study import create as create_study, digest as study_digest, load as load_study
from omp_platform.tx.regional_setup import setup_issues
from omp_platform.tx.simulation_spec import normalize_project
from pyfluent_mcp_compat.backends.steady import _ensure_species_mixture
from pyfluent_mcp_compat.server import OmpMcpServer


class TestP0P2Refactors(unittest.TestCase):
    def test_compute_required_actions_single_source_of_truth(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            p01 = prepare_case_project(root, "01-mixing-elbow")
            chk01 = check_project(p01)
            self.assertEqual(chk01["required_actions"], ["solve", "deliver"])

            p02 = prepare_case_project(root, "02-conjugate-heat-transfer")
            chk02 = check_project(p02)
            self.assertEqual(chk02["required_actions"], ["solve", "qualify"])

            # Adding figures to v3 automatically adds 'deliver'
            raw02 = json.loads((p02 / "project.json").read_text(encoding="utf-8"))
            raw02["figures"] = ["convergence_dashboard"]
            (p02 / "project.json").write_text(json.dumps(raw02), encoding="utf-8")
            chk02_fig = check_project(p02)
            self.assertEqual(chk02_fig["required_actions"], ["solve", "qualify", "deliver"])
            self.assertEqual(chk02_fig["physical_sha256"], chk02["physical_sha256"])

            # MCP grant_manage(propose) without explicit allow_actions uses compute_required_actions
            run = init_project_run(p01, decision="verify unified actions")
            srv = OmpMcpServer(backend_mode="fake", allowed_roots=[root])
            srv.call_tool("set_workflow_phase", {"run_dir": run["run_dir"], "layer": "frame"})
            prop = srv.call_tool("grant_manage", {"run_dir": run["run_dir"], "action": "propose"})
            self.assertEqual(prop["status"], "pending-human")
            self.assertEqual(prop["allow_actions"], ["solve", "deliver"])
            self.assertIn("host_budget_advisory", prop)

    def test_ke_realizable_auto_second_order_and_forbids_explicit_first_order(self) -> None:
        # v3 RegionalSpec
        raw05 = load_case_spec("05-catalytic-converter")
        raw05["solution"]["stages"][0].pop("discretization", None)
        norm05, _ = normalize_project(raw05)
        self.assertEqual(
            norm05["solution"]["stages"][-1]["discretization"],
            {"k": "second-order-upwind", "epsilon": "second-order-upwind"},
        )
        raw05_bad = deepcopy(raw05)
        raw05_bad["solution"]["stages"][0]["discretization"] = {"k": "first-order-upwind"}
        with self.assertRaisesRegex(ValueError, "second order"):
            normalize_project(raw05_bad)

        # v2 SimulationSpec
        raw01 = load_case_spec("01-mixing-elbow")
        raw01["physics"]["turbulence"] = "k-epsilon-realizable"
        norm01, _ = normalize_project(raw01)
        self.assertEqual(
            norm01["solution"]["stages"][-1]["discretization"],
            {"k": "second-order-upwind", "epsilon": "second-order-upwind"},
        )
        raw01_bad = deepcopy(raw01)
        raw01_bad["solution"]["stages"][0]["discretization"] = {"epsilon": "first-order-upwind"}
        with self.assertRaisesRegex(ValueError, "second-order"):
            normalize_project(raw01_bad)

    def test_layered_memory_admission_and_host_budget_advisory(self) -> None:
        limits = {"max_cores": 2, "max_ram_gb": 8.0, "min_free_disk_gb": 0.0, "max_wall_seconds": 600}
        floor = estimate_admission_ram_gb(limits, cell_count=255_000)
        self.assertIsNotNone(floor)
        self.assertAlmostEqual(floor, 2.206, places=2)

        with tempfile.TemporaryDirectory() as tmp:
            # 3.37 GB available on 16 GB host should admit an 8 GB capped 2-core 255k case
            with mock.patch("psutil.virtual_memory", return_value=mock.MagicMock(available=int(3.37 * 1e9))), mock.patch(
                "omp_platform.jobs.supervision.reserved_workstation_resources", return_value={"reserved_ram_gb": 0.0, "reserved_cores": 0.0}
            ):
                advisory = host_budget_advisory(tmp, limits, cell_count=255_000)
                self.assertTrue(advisory["would_pass_admission"])
                check_budget(tmp, limits, 0, admission=True, cell_count=255_000)

            # 1.8 GB available is below the 2.206 GB startup floor -> must still block
            with mock.patch("psutil.virtual_memory", return_value=mock.MagicMock(available=int(1.8 * 1e9))), mock.patch(
                "omp_platform.jobs.supervision.reserved_workstation_resources", return_value={"reserved_ram_gb": 0.0, "reserved_cores": 0.0}
            ):
                advisory_low = host_budget_advisory(tmp, limits, cell_count=255_000)
                self.assertFalse(advisory_low["would_pass_admission"])
                with self.assertRaisesRegex(RunStoreError, "insufficient_available_memory"):
                    check_budget(tmp, limits, 0, admission=True, cell_count=255_000)

    def test_conformal_fluid_continuity_connected_component_validation(self) -> None:
        raw = load_case_spec("05-catalytic-converter")
        raw["regions"]["upstream"] = {"kind": "fluid", "material": "nitrogen", "zone": "fluid-upstream"}
        raw["boundaries"]["inlet"]["region"] = "upstream"
        raw["boundaries"]["wall_upstream"] = {
            "kind": "wall",
            "region": "upstream",
            "zone": "wall-upstream",
            "heat_flux_w_m2": 0.0,
        }
        raw["interfaces"]["duct_to_substrate"] = {
            "kind": "fluid-continuity",
            "region_a": "upstream",
            "region_b": "substrate_flow",
            "zone": "int-duct-sub",
            "connection": "conformal",
        }
        norm, _ = normalize_project(raw)
        self.assertEqual(setup_issues(norm), [])

        # Disconnected third fluid region without inlet/outlet must still be rejected
        raw_disc = deepcopy(raw)
        raw_disc["regions"]["isolated_fluid"] = {"kind": "fluid", "material": "nitrogen", "zone": "fluid-isolated"}
        raw_disc["boundaries"]["wall_isolated"] = {
            "kind": "wall",
            "region": "isolated_fluid",
            "zone": "wall-isolated",
            "heat_flux_w_m2": 0.0,
        }
        norm_disc, _ = normalize_project(raw_disc)
        self.assertIn("unbalanced_flow_path", {i["code"] for i in setup_issues(norm_disc)})

    def test_ensure_species_mixture_tui_fallback_and_readback(self) -> None:
        class _Val:
            def __init__(self, v):
                self._v = v
            def get_state(self):
                return self._v
            def set_state(self, v):
                self._v = v

        class _Mixtures(dict):
            def get_object_names(self):
                return list(self.keys())

        mixtures = _Mixtures(
            {"mixture-template": SimpleNamespace(species=SimpleNamespace(volumetric=_Val(["h2o", "o2", "n2"])))}
        )
        energy = _Val(False)
        setup = SimpleNamespace(
            materials=SimpleNamespace(mixture=mixtures),
            models=SimpleNamespace(energy=SimpleNamespace(enabled=energy)),
        )
        tui_calls = []

        def _change_create(*args):
            tui_calls.append(args)
            energy.set_state(True)  # Simulate Fluent 24.2 SP0 auto-enabling energy
            new_name = args[1]
            n_sp = int(args[3])
            sp_list = list(args[4 : 4 + n_sp])
            mixtures[new_name] = SimpleNamespace(species=SimpleNamespace(volumetric=_Val(sp_list)))

        session = SimpleNamespace(tui=SimpleNamespace(define=SimpleNamespace(materials=SimpleNamespace(change_create=_change_create))))
        _ensure_species_mixture(session, setup, "methane-air-nonreacting", ["ch4", "o2", "n2"], energy_enabled=False)
        self.assertEqual(len(tui_calls), 1)
        self.assertFalse(energy.get_state())
        self.assertEqual(mixtures["methane-air-nonreacting"].species.volumetric.get_state(), ["ch4", "o2", "n2"])

        # Missing TUI must fail closed when requested mixture is absent
        session_no_tui = SimpleNamespace()
        with self.assertRaisesRegex(ValueError, "mixture_not_configured"):
            _ensure_species_mixture(session_no_tui, setup, "absent-mix", ["co2", "n2"], energy_enabled=False)

    def test_prepare_continuation_run_preserves_original_immutability(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            proj = prepare_case_project(root, "06-exhaust-system-ftm")
            orig_proj_sha = sha256_file(proj / "project.json")
            orig_manifest_sha = sha256_file(proj / "inputs" / "input_manifest.json")
            run = init_project_run(proj, decision="initial 200-iter run")
            run_dir = Path(run["run_dir"])
            final_dir = run_dir / "solve" / "final"
            final_dir.mkdir(parents=True, exist_ok=True)
            (final_dir / "final.cas.h5").write_bytes(b"cas-bytes")
            (final_dir / "final.dat.h5").write_bytes(b"dat-bytes")

            cont = prepare_continuation_run(run_dir, extra_iterations=250)
            self.assertEqual(cont["status"], "ok")
            self.assertEqual(cont["extra_iterations"], 250)
            self.assertEqual(cont["grant_proposal"]["status"], "pending-human")
            self.assertIn("host_budget_advisory", cont)
            # Original project untouched
            self.assertEqual(sha256_file(proj / "project.json"), orig_proj_sha)
            self.assertEqual(sha256_file(proj / "inputs" / "input_manifest.json"), orig_manifest_sha)
            # Continuation project frozen as case_data + resume, preserving CFF Case File basename
            cont_spec = json.loads((Path(cont["continuation_project_dir"]) / "project.json").read_text(encoding="utf-8"))
            self.assertEqual(cont_spec["source"]["kind"], "case_data")
            self.assertEqual(cont_spec["source"]["rel_path"], "inputs/geometry/final.cas.h5")
            self.assertEqual(cont_spec["source"]["data_rel_path"], "inputs/geometry/final.dat.h5")
            self.assertEqual(cont_spec["source"]["coord_unit"], "m")
            self.assertNotIn("scale_factor", cont_spec["source"])
            self.assertEqual(cont_spec["solution"]["initialization"], "resume")
            self.assertEqual(cont_spec["solution"]["stages"][0]["iterations"], 250)

    def test_study_batch_approve_bound_to_definition_sha256(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            proj = prepare_case_project(root, "03-parametric-static-mixer")
            plan = json.loads((case_dir("03-parametric-static-mixer") / "study_plan.json").read_text(encoding="utf-8"))
            created = create_study(proj, plan)
            control_path = Path(created["control"])
            defn = load_study(RunStore(control_path))
            target_id = study_digest(defn)[:16]

            secret = "unit-test-study-secret"
            good_token = compute_approval_hmac(
                secret,
                action="study_approve",
                target_id=target_id,
                actor="liuyue",
                run_id=control_path.name,
            )
            base_args = dict(
                action="approve",
                path=control_path,
                plan=None,
                point=None,
                grantor="liuyue",
                require_tty=False,
                issued_at=None,
                resume=False,
                plot=False,
                field_display="smooth",
                compare_control=None,
            )
            with mock.patch.dict(os.environ, {"OMP_FLUENT_APPROVAL_SECRET": secret}):
                with self.assertRaises(OobAuthError):
                    study_command(SimpleNamespace(**base_args, approval_token="0" * 64))
                res = study_command(SimpleNamespace(**base_args, approval_token=good_token))
            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["approval_method"], "oob-hmac-token")
            self.assertEqual(len(res["points"]), len(defn["points"]))
            approved_count = 0
            deferred_count = 0
            for name, row in res["points"].items():
                if row["state"] == "approved":
                    approved_count += 1
                    grant = RunStore(Path(row["run"])).get_active_grant()
                    self.assertIsNotNone(grant)
                    self.assertEqual(grant["grant_id"], row["grant_id"])
                else:
                    self.assertEqual(row["state"], "deferred_until_parent_complete")
                    deferred_count += 1
            self.assertGreaterEqual(approved_count, 1)
            self.assertEqual(approved_count + deferred_count, len(defn["points"]))
            receipt = RunStore(control_path).get_kv("study_batch_approval")
            self.assertEqual(receipt["definition_sha256"], study_digest(defn))

    @unittest.skipUnless(
        all(importlib.util.find_spec(mod) is not None for mod in ("matplotlib", "pymupdf", "PIL")),
        "requires optional figures dependencies (matplotlib, pymupdf, pillow)",
    )
    def test_convergence_dashboard_end_to_end_print_and_pixel_qc(self) -> None:
        from omp_platform.viz.solve_figures import _render_convergence_dashboard

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            proj = prepare_case_project(root, "02-conjugate-heat-transfer")
            run = init_project_run(proj, decision="test convergence dashboard print QC")
            store = RunStore(run["run_dir"])
            spec = store.verify_spec_snapshot_integrity()["spec"]
            fake_audit = {
                "overall_verdict": "EVIDENCE-COMPLETE",
                "matrix": [
                    {"metric": "mass:fluid_fin", "observed": 1.2e-11, "tolerance": 1e-3, "basis": "incoming_mass", "verdict": "EVIDENCE-COMPLETE"},
                    {"metric": "interface:tube_to_fin:relative", "observed": 7.4e-14, "tolerance": 1e-2, "basis": "frozen_reference_w", "verdict": "EVIDENCE-COMPLETE"},
                    {"metric": "global:relative", "observed": 4.0e-10, "tolerance": 1e-2, "basis": "frozen_reference_w", "verdict": "EVIDENCE-COMPLETE"},
                ],
                "regions": {
                    "fluid_fin": {"volume_average_k": 294.0},
                    "solid_fin": {"volume_average_k": 352.18},
                    "solid_tube": {"volume_average_k": 352.20},
                },
                "observables": {"fin_heat_duty": 0.3975},
            }
            fake_obs = {
                "stages": [
                    {
                        "last": {
                            "iter": 100,
                            "values": {
                                "continuity": 1.1e-6,
                                "x-velocity": 1.8e-10,
                                "y-velocity": 1.0e-10,
                                "z-velocity": 1.3e-10,
                                "energy": 3.1e-14,
                            },
                        }
                    }
                ]
            }
            receipt = {"cas_sha256": "a" * 64, "dat_sha256": "b" * 64}
            with mock.patch("omp_platform.viz.solve_figures.audit_run_flux", return_value=fake_audit), mock.patch(
                "omp_platform.viz.solve_figures.terminal_observation", return_value=fake_obs
            ):
                out = _render_convergence_dashboard(
                    store,
                    "convergence_dashboard",
                    "thesis-cn",
                    spec,
                    receipt,
                    {"tx_id": "tx-unit"},
                )
            self.assertTrue(out.get("image_rendered"), out)
            self.assertEqual(out.get("verdict"), "EVIDENCE-COMPLETE")
            self.assertTrue(Path(out["image_path"]).is_file())


if __name__ == "__main__":
    unittest.main()
