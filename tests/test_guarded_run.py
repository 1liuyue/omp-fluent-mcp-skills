"""Unit tests for GuardedFluentRun fail-closed gates against the real validate_run.py."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import time
import types
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from omp_platform.evidence_io import RunArtifactStore  # noqa: E402
from omp_platform.guarded_run import (  # noqa: E402
    GateValidationError,
    GuardedFluentRun,
    MutationError,
    RunLimits,
)
from omp_platform.permission_grant import create_grant, revoke_grant  # noqa: E402
from omp_platform.yplus_audit import audit_yplus_arrays  # noqa: E402


class _MockNode:
    def __init__(self, val, *, set_error: Exception | None = None, readback=None):
        self._val = val
        self._set_error = set_error
        self._readback = readback

    def get_state(self):
        return self._val if self._readback is None else self._readback

    def set_state(self, val):
        if self._set_error is not None:
            raise self._set_error
        self._val = val


class _MockCheckpoint:
    def __init__(self, name: str, path: Path, *, journal_seq: int):
        self.name = name
        self.path = str(path)
        self.include_data = True
        self.reason = "approved-transaction"
        self.journal_seq = journal_seq
        self.created_at = time.time()

    def to_dict(self):
        return {
            "name": self.name,
            "path": self.path,
            "include_data": self.include_data,
            "reason": self.reason,
            "journal_seq": self.journal_seq,
            "created_at": self.created_at,
        }


class _MockResilient:
    """Deterministic stand-in for a resilient session's checkpoint/rollback pair."""

    def __init__(self, run_dir: Path):
        self._root = run_dir / ".evidence" / "checkpoints"
        self.armed: list[str] = []
        self.rolled_back: list[str] = []
        self._seq = 0

    def _write(self, name: str) -> _MockCheckpoint:
        self._seq += 1
        path = self._root / f"{name}.cas.h5"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"mock-checkpoint")
        return _MockCheckpoint(name, path, journal_seq=self._seq)

    def checkpoint(self, name: str) -> _MockCheckpoint:
        self.armed.append(name)
        return self._write(name)

    def rollback(self, name: str | None = None) -> _MockCheckpoint:
        name = name or (self.armed[-1] if self.armed else "")
        if name not in self.armed:
            raise RuntimeError(f"no checkpoint named {name!r}")
        self.rolled_back.append(name)
        return self._write(name)


class _MockZones:
    def __init__(self, names):
        self._names = list(names)

    def get_object_names(self):
        return list(self._names)


class _MockBatch:
    def __init__(self):
        self._reqs = []

    def add_requests(self, *reqs):
        self._reqs.extend(reqs)

    def get_response(self):
        return self

    def get_field_data(self, req):
        z = req.surfaces[0]
        if getattr(req, "field_name", None) == "y-plus":
            return {z: np.array([45.0, 62.0, 88.0, 120.0])}
        return {z: np.array([[1.5, 0.0, 0.0], [2.0, 0.0, 0.0], [2.5, 0.0, 0.0], [3.0, 0.0, 0.0]])}


class _MockSolver:
    def __init__(self, run_dir: Path, *, flux_text: str | None = None, empty_monitors: bool = False):
        self._run_dir = run_dir
        self._flux_text = flux_text
        self._exited = False
        self.settings = types.SimpleNamespace(
            file=types.SimpleNamespace(
                read_case_data=lambda file_name: None,
                write_case_data=lambda file_name: Path(file_name).write_bytes(b"cas"),
            ),
            setup=types.SimpleNamespace(
                boundary_conditions=types.SimpleNamespace(
                    mass_flow_inlet=_MockZones(["inlet_face"]),
                    pressure_outlet=_MockZones(["outlet_face"]),
                    wall=_MockZones(["wall_shaft", "wall_elbow"]),
                ),
                models=types.SimpleNamespace(viscous=types.SimpleNamespace(model=_MockNode("k-omega"))),
            ),
            solution=types.SimpleNamespace(
                methods=types.SimpleNamespace(
                    p_v_coupling=types.SimpleNamespace(flow_scheme=_MockNode("Coupled")),
                    discretization_scheme=_MockNode({"pressure": "second-order", "mom": "second-order-upwind"}),
                ),
                run_calculation=types.SimpleNamespace(iterate=lambda iter_count: None),
            ),
            results=types.SimpleNamespace(
                report=types.SimpleNamespace(
                    fluxes=types.SimpleNamespace(mass_flow=self._write_flux),
                )
            ),
        )
        self.resilient = _MockResilient(run_dir)
        self.fields = types.SimpleNamespace(
            field_data=types.SimpleNamespace(
                new_batch=lambda: _MockBatch(),
                get_field_data=lambda req: _MockBatch().get_field_data(req),
            ),
            reduction=types.SimpleNamespace(area=lambda locations: 9.0),
        )
        self.monitors = types.SimpleNamespace(
            get_monitor_set_data=lambda monitor_set_name: (
                [1, 2, 3] if not empty_monitors else [],
                {
                    "continuity": [5e-2, 4e-2, 3.5e-2] if not empty_monitors else [],
                    "x-velocity": [3e-5, 2.5e-5, 2.2e-5] if not empty_monitors else [],
                },
            )
        )

    def _write_flux(self, zones, write_to_file, file_name):
        txt = self._flux_text or (
            "Mass Flow Rate (kg/s)\n"
            "  inlet_face         549.65305\n"
            "  outlet_face       -549.64915\n"
            "  Net                  0.00390\n"
        )
        Path(file_name).write_text(txt, encoding="utf-8")

    def exit(self):
        self._exited = True


_FAKE_FLUENT_CORE = types.SimpleNamespace(
    ScalarFieldDataRequest=lambda surfaces, field_name, node_value=False: types.SimpleNamespace(
        surfaces=surfaces, field_name=field_name, node_value=node_value
    ),
    SurfaceDataType=types.SimpleNamespace(FacesNormal="FacesNormal"),
    SurfaceFieldDataRequest=lambda surfaces, data_types: types.SimpleNamespace(
        surfaces=surfaces, data_types=data_types
    ),
)


class _RunHarness(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.src_cas = self.tmp_path / "source.cas.h5"
        self.src_dat = self.tmp_path / "source.dat.h5"
        self.src_cas.write_bytes(b"mock-case-content")
        self.src_dat.write_bytes(b"mock-data-content")
        self.run_dir = self.tmp_path / "run_guarded_01"
        self._orig_mod = sys.modules.get("ansys.fluent.core")
        sys.modules["ansys.fluent.core"] = _FAKE_FLUENT_CORE  # type: ignore[assignment]

    def tearDown(self) -> None:
        if self._orig_mod is None:
            sys.modules.pop("ansys.fluent.core", None)
        else:
            sys.modules["ansys.fluent.core"] = self._orig_mod
        self._tmp.cleanup()

    def make(self, *, strict_validate: bool = False, **kwargs) -> GuardedFluentRun:
        # Synthetic inputs are confined to this temporary mock solver test.
        manifest = self.tmp_path / "mock-profile.json"
        manifest.write_text(json.dumps({
            "profile_id": "unit-test", "source": {"service_pack": 0, "product_version": "24.2.0"},
            "fingerprint": {"profile": "a" * 64}, "mutations_allowed": True,
            "verification": {"mock": "PASS"},
        }), encoding="utf-8")
        kwargs.setdefault("profile_manifest", manifest)
        return GuardedFluentRun(
            self.run_dir,
            mode="resume",
            decision="Unit test guarded resume with auto wall y+ & validate_run.py",
            inputs={"case": self.src_cas, "data": self.src_dat},
            wall_treatment="sst_auto",
            limits=RunLimits(),
            strict_validate=strict_validate,
            grantor="test-operator",
            grant_scope="write-approved",
            **kwargs,
        )

    def artifact(self, rel_path: str) -> Path:
        return RunArtifactStore(self.run_dir).path_for(rel_path)
    def mesh_evidence(self) -> dict:
        return {
            "source": "unit-test mesh readback",
            "min_orthogonal_quality": 0.8,
            "boundary_layer": {
                "layers": 3,
                "first_layer_basis": "unit-test first layer",
                "stair_step_locations": 0,
            },
        }
    def prepare_solve(self, gr: GuardedFluentRun) -> None:
        RunArtifactStore(self.run_dir).write_derived(
            "preflight_bundle.json", {"overall_status": "PASS", "blockers": []}
        )
        gr.load_case_data(self.src_cas, mesh_evidence=self.mesh_evidence())
        resource_path = self.artifact("resource_status.json")
        resource = json.loads(resource_path.read_text(encoding="utf-8"))
        resource["licenses"] = [{"endpoint": "1055@localhost", "status": "checked_out", "active": True}]
        resource_path.write_text(json.dumps(resource, indent=2), encoding="utf-8")
    def events(self) -> list[dict]:
        path = self.artifact("events.jsonl")
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    def receipts(self) -> list[dict]:
        directory = RunArtifactStore(self.run_dir).layout.version_dir() / "receipts"
        if not directory.is_dir():
            return []
        return [
            item
            for item in (
                json.loads(path.read_text(encoding="utf-8"))
                for path in sorted(directory.glob("*.json"))
            )
            if item.get("kind") == "approved_transaction"
        ]


class TestGuardedRun(_RunHarness):
    def test_sst_auto_wall_treatment_bands(self) -> None:
        res_ok = audit_yplus_arrays([0.5, 45.0, 90.0, 180.0], face_areas=[1.0, 3.0, 3.0, 3.0], wall_treatment="sst_auto")
        self.assertEqual(res_ok["status"], "EVIDENCE-COMPLETE")
        res_bad = audit_yplus_arrays([10.0, 15.0, 20.0, 400.0], face_areas=[2.5, 2.5, 2.5, 2.5], wall_treatment="sst_auto")
        self.assertEqual(res_bad["status"], "FAIL")

    def test_auto_closures_run_and_report_unclosed_handover(self) -> None:
        mock_solver = _MockSolver(self.run_dir)
        with self.make(strict_validate=False) as gr:
            gr.attach_solver(mock_solver, owned=True)
            self.prepare_solve(gr)
            gr.iterate(3)
            # Deliberately skip audit_conservation/audit_wall_yplus: __exit__ must run them.

        self.assertTrue(mock_solver._exited)
        for name in ("baseline.json", "mesh.json", "fluxes.json", "wall_resolution.json"):
            self.assertTrue(self.artifact(f"derived/{name}").is_file(), name)
        self.assertTrue(self.artifact("resource_status.json").is_file())
        self.assertEqual(gr._validation_result["structural_problem_count"], 0)
        self.assertEqual(gr._validation_result["exit_code"], 3)
        self.assertEqual(gr._validation_result["closure_status"], "UNCLOSED")
        self.assertEqual(gr._validation_result["overall"], "UNCLOSED")
        self.assertFalse(gr._validation_result["closure"]["closed"])
        recorded = {
            gate["name"]: gate["verdict"]
            for gate in json.loads(self.artifact("gates.json").read_text(encoding="utf-8"))["gates"]
        }
        self.assertEqual(gr._validation_result["closure"]["delivery"], recorded["delivery"])
        self.assertIn(
            ("delivery", recorded["delivery"]),
            [
                (gate["name"], gate["verdict"])
                for gate in gr._validation_result["closure"]["open_gates"]
            ],
        )
        run_doc = json.loads(self.artifact("run.json").read_text(encoding="utf-8"))
        grant_id = run_doc["authorization"]["grant"]["grant_id"]
        iterate_event = next(event for event in self.events() if event["action"] == "iterate")
        self.assertEqual(iterate_event["grant_id"], grant_id)

        wall_doc = json.loads(self.artifact("derived/wall_resolution.json").read_text(encoding="utf-8"))
        self.assertAlmostEqual(wall_doc["coverage"]["total_area"], 18.0, places=4)
        for zone in wall_doc["zones"]:
            self.assertIn("log_law_30_to_300", zone["area_fraction_pct"])
            self.assertAlmostEqual(zone["area"], 9.0, places=4)

    def test_strict_validate_rejects_unclosed_run(self) -> None:
        with self.assertRaises(GateValidationError) as ctx:
            with self.make(strict_validate=True) as gr:
                gr.attach_solver(_MockSolver(self.run_dir), owned=True)
                self.prepare_solve(gr)
                gr.iterate(3)
        self.assertIn("UNCLOSED", str(ctx.exception))
        receipt = json.loads(self.artifact("validation_receipt.json").read_text(encoding="utf-8"))
        self.assertEqual(receipt["exit_code"], 3)
        self.assertEqual(receipt["closure_status"], "UNCLOSED")
        self.assertEqual(receipt["structural_problem_count"], 0)

    def test_setter_error_is_logged_failed_and_reraised(self) -> None:
        node = _MockNode("old", set_error=RuntimeError("inactive path"))
        solver = _MockSolver(self.run_dir)
        with self.assertRaises(RuntimeError):
            with self.make() as gr:
                gr.attach_solver(solver, owned=True)
                gr.set_and_readback(node, "new", target="solution.methods.test", reason="unit test")
        failures = [rec for rec in self.events() if rec["status"] == "failed" and rec["action"] == "set_setting"]
        self.assertEqual(len(failures), 1)
        self.assertIn("inactive path", failures[0]["reason"])
        self.assertEqual(failures[0]["before"], "old")
        self.assertIsNone(failures[0]["after"])
        self.assertEqual(len(solver.resilient.armed), 1)
        self.assertEqual(solver.resilient.rolled_back, solver.resilient.armed)
        receipt, = self.receipts()
        self.assertEqual(receipt["verdict"], "FAIL")
        self.assertEqual(receipt["outcome"], "failed")
        self.assertIn("inactive path", receipt["error"])
        self.assertTrue(receipt["rollback"]["restored"])

    def test_set_and_readback_commits_evidence_complete_receipt(self) -> None:
        node = _MockNode("old")
        solver = _MockSolver(self.run_dir)
        with self.make() as gr:
            gr.attach_solver(solver, owned=True)
            after = gr.set_and_readback(
                node,
                "new",
                target="solution.methods.test",
                reason="unit test",
                idempotency_key="guarded-success",
            )
        self.assertEqual(after, "new")
        self.assertEqual(node.get_state(), "new")
        self.assertEqual(len(solver.resilient.armed), 1)
        self.assertEqual(solver.resilient.rolled_back, [])
        receipt, = self.receipts()
        self.assertEqual(receipt["verdict"], "EVIDENCE-COMPLETE")
        self.assertEqual(receipt["verdict_cap"], "EVIDENCE-COMPLETE")
        self.assertEqual(receipt["step"], "validate_setup")
        self.assertEqual(receipt["capability"], "fluent-write")
        self.assertEqual(receipt["idempotency_key"], "guarded-success")
        self.assertEqual(receipt["checkpoint"]["mode"], "resilient-checkpoint")
        self.assertIn(solver.resilient.armed[0], receipt["checkpoint"]["identity"])
        self.assertTrue(receipt["checkpoint"]["armed_utc"])
        self.assertTrue(receipt["readback"]["matches"])

    def test_set_and_readback_blocks_without_checkpoint_capability(self) -> None:
        node = _MockNode("old")
        solver = _MockSolver(self.run_dir)
        solver.resilient = None
        with self.make() as gr:
            gr.attach_solver(solver, owned=False)
            with self.assertRaises(MutationError) as ctx:
                gr.set_and_readback(node, "new", target="solution.methods.test", reason="unit test")
        self.assertEqual(node.get_state(), "old")
        self.assertIn("checkpoint", str(ctx.exception).lower())
        receipt, = self.receipts()
        self.assertEqual(receipt["verdict"], "BLOCKED")
        self.assertIsNone(receipt["checkpoint"])

    def test_set_and_readback_blocks_after_grant_revoked(self) -> None:
        node = _MockNode("old")
        solver = _MockSolver(self.run_dir)
        with self.make() as gr:
            gr.attach_solver(solver, owned=False)
            revoke_grant(self.run_dir)
            with self.assertRaises(MutationError) as ctx:
                gr.set_and_readback(node, "new", target="solution.methods.test", reason="unit test")
            # Leave the run structurally valid for the exit gate.
            create_grant(
                self.run_dir,
                grantor="unit-test-human",
                scope="write-approved",
                replace=True,
            )
        self.assertEqual(node.get_state(), "old")
        self.assertIn("permission grant", str(ctx.exception).lower())
        self.assertEqual(solver.resilient.armed, [])

    def test_readback_mismatch_raises_mutation_error(self) -> None:
        node = _MockNode("old", readback="stuck")
        solver = _MockSolver(self.run_dir)
        with self.assertRaises(MutationError):
            with self.make() as gr:
                gr.attach_solver(solver, owned=True)
                gr.set_and_readback(
                    node,
                    "new",
                    target="solution.methods.test",
                    reason="unit test",
                    idempotency_key="guarded-mismatch",
                )
        failures = [rec for rec in self.events() if rec["status"] == "failed" and rec["action"] == "set_setting"]
        self.assertEqual(len(failures), 1)
        self.assertIn("readback mismatch", failures[0]["reason"])
        self.assertEqual(solver.resilient.rolled_back, solver.resilient.armed)
        receipt, = self.receipts()
        self.assertEqual(receipt["verdict"], "FAIL")
        self.assertIn("readback mismatch", receipt["error"])
        self.assertTrue(receipt["rollback"]["restored"])

    def test_unverified_profile_blocks_mutations(self) -> None:
        manifest = self.tmp_path / "profile-manifest.json"
        manifest.write_text(
            json.dumps(
                {
                    "profile_id": "broken-profile",
                    "verification": {"settings_mutation": "FAIL"},
                    "mutations_allowed": True,
                }
            ),
            encoding="utf-8",
        )
        node = _MockNode("old")
        solver = _MockSolver(self.run_dir)
        with self.assertRaises(MutationError) as ctx:
            with self.make(profile_manifest=manifest) as gr:
                gr.attach_solver(solver, owned=True)
                gr.set_and_readback(node, "new", target="solution.methods.test", reason="unit test")
        self.assertIn("unverified", str(ctx.exception))
        self.assertEqual(node.get_state(), "old")
        self.assertEqual(solver.resilient.armed, [])

    def test_environment_gate_closes_only_with_license_and_inventory(self) -> None:
        with self.make(strict_validate=False) as gr:
            gr.attach_solver(_MockSolver(self.run_dir), owned=True)
            self.prepare_solve(gr)
            gr.iterate(3)
            gr.audit_conservation()
            gr.audit_wall_yplus()
            # Simulate the checkout that launch_fluent() records after a real launch.
            rs_path = self.artifact("resource_status.json")
            rs = json.loads(rs_path.read_text(encoding="utf-8"))
            rs["licenses"] = [{"endpoint": "1055@localhost", "status": "checked_out", "active": True}]
            rs_path.write_text(json.dumps(rs, indent=2), encoding="utf-8")

        self.assertEqual(gr._validation_result["structural_problem_count"], 0)
        gates = {
            entry["name"]: entry["verdict"]
            for entry in json.loads(self.artifact("gates.json").read_text(encoding="utf-8"))["gates"]
        }
        self.assertEqual(gates["environment"], "EVIDENCE-COMPLETE")
        adapter = json.loads(self.artifact("run.json").read_text(encoding="utf-8"))["adapters"][0]
        self.assertTrue(adapter["inventory_names"])
        self.assertNotIn("import", " ".join(adapter["inventory_names"]).lower())

    def test_l4a_artifacts_enter_final_gate_plan(self) -> None:
        with self.make(strict_validate=False) as gr:
            gr.attach_solver(_MockSolver(self.run_dir), owned=True)
            self.prepare_solve(gr)
            gr.iterate(3)
            run_path = self.artifact("run.json")
            run = json.loads(run_path.read_text(encoding="utf-8"))
            run["premises"]["numerical_claim"] = True
            if "reference_consistency" not in run["gates_declared"]:
                run["gates_declared"].append("reference_consistency")
            run_path.write_text(json.dumps(run, indent=2), encoding="utf-8")
            gr._declared_gates = list(run["gates_declared"])
            self.artifact("derived/l4a_field_validation.json").write_text(
                json.dumps({"status": "FAIL", "rollback_target": "L0"}), encoding="utf-8"
            )
        gates = {
            entry["name"]: entry
            for entry in json.loads(self.artifact("gates.json").read_text(encoding="utf-8"))["gates"]
        }
        self.assertEqual(gates["reference_consistency"]["verdict"], "FAIL")
        self.assertIn("derived/l4a_field_validation.json", gates["reference_consistency"]["evidence"])

    def test_committed_l4a_receipt_is_registered_once_after_finalize(self) -> None:
        from omp_platform.l4a_artifacts import build_l4a_receipt, commit_l4a_receipt

        with self.make(strict_validate=False) as gr:
            gr.attach_solver(_MockSolver(self.run_dir), owned=True)
            self.prepare_solve(gr)
            gr.iterate(3)
            receipt = build_l4a_receipt(
                {"status": "WARN"},
                kind="l4a_field_validation",
                producer="field_validation",
            )
            commit_l4a_receipt(
                receipt, self.run_dir, "l4a_field_validation.json", sources=("run.json",)
            )

        manifest = json.loads(self.artifact("manifest.json").read_text(encoding="utf-8"))
        entries = [
            (key, item)
            for key, item in manifest["artifacts"].items()
            if str(item.get("path", "")).endswith("l4a_field_validation.json")
        ]
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0][0], "l4a_field_validation")
        self.assertEqual(entries[0][1]["producer"], "field_validation")
        outputs = json.loads(self.artifact("outputs.json").read_text(encoding="utf-8"))
        paths = [item["path"] for item in outputs["outputs"]]
        self.assertEqual(paths.count("derived/l4a_field_validation.json"), 1)

    def test_iterate_requires_active_license_receipt(self) -> None:
        with self.make() as gr:
            gr.attach_solver(_MockSolver(self.run_dir), owned=True)
            self.prepare_solve(gr)
            resource_path = self.artifact("resource_status.json")
            resource = json.loads(resource_path.read_text(encoding="utf-8"))
            resource["licenses"] = []
            resource_path.write_text(json.dumps(resource, indent=2), encoding="utf-8")
            with self.assertRaises(MutationError) as ctx:
                gr.iterate(1)
        self.assertIn("no active checked-out license", str(ctx.exception))

    def test_iterate_blocks_without_complete_mesh_evidence(self) -> None:
        with self.make() as gr:
            gr.attach_solver(_MockSolver(self.run_dir), owned=True)
            gr.load_case_data(self.src_cas)
            RunArtifactStore(self.run_dir).write_derived(
                "preflight_bundle.json", {"overall_status": "PASS", "blockers": []}
            )
            with self.assertRaises(MutationError) as ctx:
                gr.iterate(1)
        self.assertIn("complete mesh evidence", str(ctx.exception))

    def test_no_solve_segment_leaves_convergence_untested(self) -> None:
        with self.make(strict_validate=False) as gr:
            gr.attach_solver(_MockSolver(self.run_dir, empty_monitors=True), owned=True)
            gr.load_case_data(self.src_cas)
            # No iterate(): the run never executed a solve segment.

        gate = next(
            entry
            for entry in json.loads(self.artifact("gates.json").read_text(encoding="utf-8"))["gates"]
            if entry["name"] == "convergence"
        )
        self.assertEqual(gate["verdict"], "UNKNOWN")
        self.assertIn("No solve segment", gate["reason"])

    def test_missing_net_keeps_conservation_open(self) -> None:
        flux_without_net = (
            "Mass Flow Rate (kg/s)\n"
            "  inlet_face         549.65305\n"
            "  outlet_face       -549.64915\n"
        )
        with self.make() as gr:
            gr.attach_solver(_MockSolver(self.run_dir, flux_text=flux_without_net), owned=True)
            gr.load_case_data(self.src_cas)
            summary = gr.audit_conservation()
        self.assertFalse(summary["available"])
        self.assertIn("net", summary["reason"])
        self.assertFalse(self.artifact("derived/fluxes.json").is_file())
        receipt = json.loads(self.artifact("raw/flux_receipt.json").read_text(encoding="utf-8"))
        self.assertEqual(receipt["status"], "net-unavailable")


if __name__ == "__main__":
    unittest.main()
