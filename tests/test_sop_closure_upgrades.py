"""Adversarial C1-C12 contracts for the SOP hard-closure upgrades."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

import h5py
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "packages" / "omp-fluent-mcp" / "src"
for path in (ROOT, ROOT / "packages" / "omp-fluent-mcp" / "src", SCRIPTS):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from omp_platform.checks.evidence_checks.convergence import SOLVE_OUTCOMES  # noqa: E402
from omp_platform.checks.gate_table import default_contract  # noqa: E402
from omp_platform.checks.init_run import init_run  # noqa: E402
from omp_platform.gci_sensitivity import rank_sensitivity  # noqa: E402
from omp_platform.evidence_io import RunArtifactStore  # noqa: E402
from omp_platform.guarded_run import GuardedFluentRun, MutationError  # noqa: E402
from omp_platform.monitor_audit import audit_monitor_file  # noqa: E402
from omp_platform.preflight_bundle import run_preflight_bundle  # noqa: E402
from omp_platform.checks.validate_run import Validator  # noqa: E402


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def _artifact(run_dir: Path, rel_path: str) -> Path:
    return RunArtifactStore(run_dir).path_for(rel_path)


def _source_file(base: Path) -> Path:
    source = base / "source.cas.h5"
    source.write_bytes(b"read-only-case")
    return source


def _init(base: Path, *, tier: str | None = None) -> Path:
    run_dir = base / "run"
    init_run(
        run_dir,
        mode="audit",
        decision="SOP closure contract test",
        inputs=[f"case={_source_file(base)}"],
        tier=tier,
    )
    return run_dir


def _validate(run_dir: Path) -> tuple[int, dict]:
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS / "omp_platform" / "checks" / "validate_run.py"), str(run_dir)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return proc.returncode, json.loads(proc.stdout)


def _codes(report: dict) -> set[str]:
    return {item["code"] for item in report.get("structural_problems", [])}


def _set_gate(run_dir: Path, name: str, verdict: str, evidence: list[str]) -> None:
    path = _artifact(run_dir, "gates.json")
    doc = json.loads(path.read_text(encoding="utf-8"))
    for entry in doc["gates"]:
        if entry["name"] == name:
            entry.update(
                {
                    "verdict": verdict,
                    "reason": "contract test",
                    "evidence": evidence,
                    "approver": "engineer:test" if verdict == "PASS" else None,
                    "approval_method": "operator-review" if verdict == "PASS" else None,
                }
            )
            break
    else:
        raise AssertionError(f"gate {name} not declared")
    _write_json(path, doc)


def _solver(*, iters: list[int], continuity: list[float], iterate_calls: list[int] | None = None):
    calls = iterate_calls if iterate_calls is not None else []

    def iterate(count):
        calls.append(int(count))

    return types.SimpleNamespace(
        settings=types.SimpleNamespace(
            solution=types.SimpleNamespace(run_calculation=types.SimpleNamespace(iterate=iterate))
        ),
        monitors=types.SimpleNamespace(
            get_monitor_set_data=lambda monitor_set_name: (iters, {"continuity": continuity})
        ),
    )


def _valid_step(path: Path) -> None:
    path.write_text(
        "ISO-10303-21;\nHEADER;\nFILE_NAME('fluid','',(''),(''),'','','');\n"
        "FILE_SCHEMA(('AP214'));\nENDSEC;\nDATA;\n#1=SI_UNIT($,.METRE.);\n"
        "#2=CLOSED_SHELL('shell',());\n#3=MANIFOLD_SOLID_BREP('fluid',#2);\n"
        "ENDSEC;\nEND-ISO-10303-21;\n",
        encoding="ascii",
    )


def _mesh_h5(path: Path, *, garbled: bool = False) -> None:
    name = "wall____" if garbled else "wall"
    with h5py.File(path, "w") as handle:
        faces = handle.create_group("meshes/1/faces/zoneTopology")
        faces.create_dataset("name", data=np.array([name.encode("utf-8")]))
        faces.create_dataset("zoneType", data=np.array([3], dtype=np.int32))
        faces.create_dataset("minId", data=np.array([1], dtype=np.int64))
        faces.create_dataset("maxId", data=np.array([1], dtype=np.int64))
        cells = handle.create_group("meshes/1/cells/zoneTopology")
        cells.create_dataset("name", data=np.array([b"fluid"]))
        ctype = handle.create_group("meshes/1/cells/ctype/1")
        ctype.create_dataset("cell-types", data=np.array([4], dtype=np.int32))
        coords = handle.create_group("meshes/1/nodes/coords")
        coords.create_dataset("1", data=np.array([[0.0, 0.0, 0.0], [1.0, 1.0, 1.0]]))


class PreflightBundleTests(unittest.TestCase):
    def test_c1_conflict_fails_and_persists_strict_json(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            run_dir = _init(base)
            result = run_preflight_bundle(
                run_dir,
                operating_point_kwargs={
                    "temp_c": 50.0,
                    "diameter_m": 2.8,
                    "q_normal_nm3_h": 350000.0,
                    "mass_flow_kg_s": 1.0,
                },
            )
            self.assertEqual(result["overall_status"], "FAIL")
            self.assertTrue(result["blockers"])
            path = _artifact(run_dir, "derived/preflight_bundle.json")
            self.assertTrue(path.is_file())
            json.dumps(json.loads(path.read_text(encoding="utf-8")), allow_nan=False)

    def test_c2_all_checks_complete_without_pass(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            run_dir = _init(base)
            step = base / "fluid.step"
            mesh = base / "fluid.msh.h5"
            _valid_step(step)
            _mesh_h5(mesh)
            resources = {
                "verdict": "EVIDENCE-COMPLETE",
                "reasons": [],
                "recommended_abort_limits": [
                    {"metric": "commit", "threshold": 85.0, "units": "%", "action": "abort"}
                ],
            }
            with patch(
                "omp_platform.preflight_bundle.probe_resources",
                return_value=types.SimpleNamespace(to_dict=lambda: resources),
            ):
                result = run_preflight_bundle(
                    run_dir,
                    operating_point_kwargs={"temp_c": 50.0, "diameter_m": 2.8, "q_normal_nm3_h": 350000.0},
                    step_path=step,
                    mesh_h5_path=mesh,
                    oracle_spec={"rho": 1.09, "velocity": 20.75, "diameter": 2.8, "mu": 1.96e-5},
                    pitfalls_text="pm/boundaries",
                    preflight_kwargs={},
                )
            self.assertEqual(result["overall_status"], "EVIDENCE-COMPLETE")
            self.assertNotEqual(result["overall_status"], "PASS")
            self.assertEqual(result["blockers"], [])
            run = json.loads(_artifact(run_dir, "run.json").read_text(encoding="utf-8"))
            self.assertEqual(run["limits"]["abort"], resources["recommended_abort_limits"])

    def test_c3_failed_preflight_blocks_before_iterate(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            source = _source_file(base)
            run_dir = base / "guarded"
            calls: list[int] = []
            guarded = GuardedFluentRun(
                run_dir,
                mode="resume",
                decision="preflight must block",
                inputs={"case": source},
                strict_validate=False,
                grantor="test-operator",
                grant_scope="write-approved",
            )
            with self.assertRaises(MutationError):
                with guarded:
                    guarded.attach_solver(_solver(iters=[1], continuity=[1e-3], iterate_calls=calls))
                    _write_json(
                        _artifact(run_dir, "derived/preflight_bundle.json"),
                        {
                            "overall_status": "FAIL",
                            "blockers": [{"gate": "inputs", "code": "conflict", "message": "conflict"}],
                            "checks": {},
                        },
                    )
                    guarded.iterate(1)
            self.assertEqual(calls, [])
            events = [json.loads(line) for line in _artifact(run_dir, "events.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertTrue(any(event["status"] == "blocked" for event in events))

    def test_c4_validator_rejects_unaccepted_preflight_blocker(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            run_dir = _init(Path(directory))
            _write_json(
                _artifact(run_dir, "derived/preflight_bundle.json"),
                {
                    "overall_status": "FAIL",
                    "blockers": [{"gate": "inputs", "code": "conflict", "message": "conflict"}],
                    "checks": {},
                },
            )
            _set_gate(run_dir, "inputs", "EVIDENCE-COMPLETE", ["run.json", "derived/preflight_bundle.json"])
            code, report = _validate(run_dir)
            self.assertEqual(code, 2)
            self.assertIn("preflight.blocker-unresolved", _codes(report))


class ConvergenceContractTests(unittest.TestCase):
    def test_c5_continuity_plateau_is_stalled(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            guarded = GuardedFluentRun(
                base / "run",
                mode="resume",
                decision="plateau contract",
                inputs={"case": _source_file(base)},
                strict_validate=False,
                grantor="test-operator",
                grant_scope="write-approved",
            )
            with guarded:
                guarded.attach_solver(_solver(iters=[1, 2, 3], continuity=[1e-2, 1e-2, 1e-2]))
                guarded.audit_convergence()
            result = json.loads(_artifact(guarded.run_dir, "derived/convergence_check.json").read_text(encoding="utf-8"))
            self.assertEqual(result["solve_outcome"], "stalled")
            self.assertEqual(result["outcome_detail"], "limit_cycle_plateau")
            self.assertIn(result["solve_outcome"], SOLVE_OUTCOMES)
            self.assertNotIn(result["solve_outcome"], {"limit_cycle_plateau", "no_iterations"})

    def test_c6_monitor_drift_blocks_convergence_promotion(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            guarded = GuardedFluentRun(
                base / "run",
                mode="resume",
                decision="monitor drift contract",
                inputs={"case": _source_file(base)},
                strict_validate=False,
                grantor="test-operator",
                grant_scope="write-approved",
            )
            with guarded:
                guarded.attach_solver(_solver(iters=list(range(1, 11)), continuity=[1e-5] * 10))
                (guarded.layout.control_path("logs") / "monitor.out").write_text(
                    '("Iteration" "dp")\n' + "".join(f"{i} {100.0 + i}\n" for i in range(1, 11)),
                    encoding="utf-8",
                )
                guarded.audit_convergence()
            result = json.loads(_artifact(guarded.run_dir, "derived/convergence_check.json").read_text(encoding="utf-8"))
            self.assertEqual(result["solve_outcome"], "unconverged")
            self.assertEqual(result["outcome_detail"], "monitor_drifting_or_nonfinite")
            _set_gate(
                guarded.run_dir,
                "convergence",
                "EVIDENCE-COMPLETE",
                ["derived/convergence_check.json", "derived/series.json"],
            )
            code, report = _validate(guarded.run_dir)
            self.assertEqual(code, 2)
            self.assertIn("convergence.monitor-unstable", _codes(report))

    def test_c7_mutation_cursor_discards_old_monitor_rows(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            guarded = GuardedFluentRun(
                base / "run",
                mode="resume",
                decision="mutation cursor contract",
                inputs={"case": _source_file(base)},
                strict_validate=False,
                grantor="test-operator",
                grant_scope="write-approved",
            )
            with guarded:
                guarded.attach_solver(_solver(iters=list(range(1, 61)), continuity=[1e-5] * 60))
                guarded._log_event(
                    phase="execute",
                    action="set_setting",
                    target="solution.methods.discretization_scheme",
                    status="success",
                    mutating=True,
                    before="first",
                    after="second",
                    readback="second",
                    reason="single-variable trial",
                    at_iter=50,
                )
                rows = [f"{i} {100.0 if i <= 50 else 100.0 + (i - 50) * 2.0}\n" for i in range(1, 61)]
                rows.append("50 100.0\n")
                (guarded.layout.control_path("logs") / "monitor.out").write_text('("Iteration" "dp")\n' + "".join(rows), encoding="utf-8")
                guarded.audit_convergence()
                direct = audit_monitor_file(guarded.layout.control_path("logs") / "monitor.out", min_iteration=50)
            result = json.loads(_artifact(guarded.run_dir, "derived/convergence_check.json").read_text(encoding="utf-8"))
            self.assertEqual(result["valid_from_iter"], 50)
            self.assertEqual(result["active_iteration_count"], 10)
            self.assertEqual(direct["discarded_pre_mutation_rows"], 50)
            self.assertEqual(direct["discarded_duplicate_rows"], 1)
            self.assertEqual(direct["monitors"][0]["samples_total"], 10)
            self.assertIn(direct["status"], {"FAIL", "UNKNOWN"})
            self.assertEqual(result["monitor_audits"][0]["status"], direct["status"])


class L4aAndTierContractTests(unittest.TestCase):
    def test_c8_sensitivity_backfill_is_committed_in_receipt_not_run_json(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            run_dir = _init(Path(directory))
            run_path = _artifact(run_dir, "run.json")
            run = json.loads(run_path.read_text(encoding="utf-8"))
            run["input_provenance"] = [
                {"parameter": "roughness", "tier": "C", "source": "assumed", "sensitivity_evidence": None},
                {"parameter": "mass_flow", "tier": "A", "source": "measured", "sensitivity_evidence": "derived/existing.json"},
                {"parameter": "other", "tier": "C", "source": "assumed", "sensitivity_evidence": None},
            ]
            _write_json(run_path, run)
            run_before = run_path.read_text(encoding="utf-8")
            result = rank_sensitivity(
                baseline_value=100.0,
                perturbations=[
                    {"parameter": "roughness", "tier": "C", "perturbed_value": 120.0},
                    {"parameter": "mass_flow", "tier": "A", "perturbed_value": 101.0},
                ],
                run_dir=run_dir,
            )
            self.assertEqual(result["rollback_target"], "L0")
            self.assertTrue(_artifact(run_dir, "derived/l4a_sensitivity.json").is_file())
            self.assertEqual(run_path.read_text(encoding="utf-8"), run_before)
            link = result["provenance"]["sensitivity_evidence"]
            self.assertEqual(link["locator"], "derived/l4a_sensitivity.json")
            self.assertEqual(link["parameters"], ["mass_flow", "roughness"])
            self.assertEqual(link["backfilled_parameters"], ["roughness"])
            self.assertEqual(result["provenance"]["sources"], ["run.json"])

    def test_c9_validator_requires_l0_rollback_or_acceptance(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            run_dir = _init(Path(directory))
            _write_json(
                _artifact(run_dir, "derived/l4a_sensitivity.json"),
                {"status": "WARN", "rollback_target": "L0", "dominant_class_c_parameters": ["roughness"]},
            )
            run_path = _artifact(run_dir, "run.json")
            run = json.loads(run_path.read_text(encoding="utf-8"))
            run["status"] = "delivered"
            run["conclusion_level"] = "documented"
            _write_json(run_path, run)
            _set_gate(run_dir, "delivery", "PASS", ["run.json", "events.jsonl", "gates.json", "outputs.json"])
            code, report = _validate(run_dir)
            self.assertEqual(code, 2)
            self.assertIn("l4a.rollback-to-l0-required", _codes(report))

    def test_c10_engineering_tier_requires_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            run_dir = _init(Path(directory), tier="engineering")
            code, report = _validate(run_dir)
            self.assertEqual(code, 2)
            self.assertIn("provenance.empty-for-tier", _codes(report))

    def test_c11_fast_tier_cannot_claim_verified_or_delivery_pass(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            run_dir = _init(base, tier="fast")
            run_path = _artifact(run_dir, "run.json")
            run = json.loads(run_path.read_text(encoding="utf-8"))
            run["status"] = "delivered"
            run["conclusion_level"] = "verified"
            _write_json(run_path, run)
            code, report = _validate(run_dir)
            self.assertEqual(code, 2)
            self.assertIn("tier.fast-ceiling", _codes(report))

            run["conclusion_level"] = "documented"
            _write_json(run_path, run)
            _set_gate(run_dir, "delivery", "PASS", ["run.json", "events.jsonl", "gates.json", "outputs.json"])
            code, report = _validate(run_dir)
            self.assertEqual(code, 2)
            self.assertIn("tier.fast-delivery-pass", _codes(report))


class RenderIntegrityTests(unittest.TestCase):
    def _payload(self, png: Path) -> dict:
        return {
            "ok": True,
            "manifest": str(png.with_suffix(".json")),
            "receipt": {"renderer": "test", "receipts": [{"scene": "p", "files": [str(png)]}]},
        }

    def test_c12_render_proves_sources_untouched_and_detects_mutation(self) -> None:
        from pyfluent_mcp_compat.adapter_viz import render_case_figure_tool

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            case = base / "case.cas.h5"
            data = base / "case.dat.h5"
            worker = base / "worker.py"
            png = base / "figure.png"
            case.write_bytes(b"case")
            data.write_bytes(b"data")
            worker.write_text("# stub\n", encoding="utf-8")
            png.write_bytes(b"png")
            args = {
                "case": str(case),
                "data": str(data),
                "scene": {"name": "p", "kind": "mesh", "surfaces": ["wall"]},
                "out_dir": str(base / "out"),
            }
            with patch("pyfluent_mcp_compat.adapter_viz.viz_worker_path", return_value=worker), patch(
                "pyfluent_mcp_compat.adapter_viz.run_child_module_file",
                return_value=(self._payload(png), None, sys.executable),
            ):
                normal = asyncio.run(render_case_figure_tool(None, **args))
            self.assertEqual(normal["status"], "ok", normal)
            self.assertIs(normal["source_flowfield_untouched"], True)

            def mutate(**kwargs):
                os.utime(data, None)
                return self._payload(png), None, sys.executable

            with patch("pyfluent_mcp_compat.adapter_viz.viz_worker_path", return_value=worker), patch(
                "pyfluent_mcp_compat.adapter_viz.run_child_module_file", side_effect=mutate
            ):
                changed = asyncio.run(render_case_figure_tool(None, **args))
            self.assertEqual(changed["status"], "error")
            self.assertEqual(changed["error_code"], "source_flowfield_mutated")


class GateHelperSmokeTests(unittest.TestCase):
    def test_mesh_preflight_checker_handles_absent_step(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "derived").mkdir()
            (root / "derived" / "mesh.json").write_text("{}", encoding="utf-8")
            (root / "derived" / "preflight_bundle.json").write_text(
                json.dumps({"checks": {"mesh_h5": {"status": "ok", "garbled_names": []}}, "blockers": []}),
                encoding="utf-8",
            )
            validator = Validator(root, default_contract())
            validator._check_mesh_pass("gates.json:mesh", ["derived/mesh.json"])
            self.assertNotIn("mesh.preflight-failed", {finding.code for finding in validator.findings})


if __name__ == "__main__":
    unittest.main()
