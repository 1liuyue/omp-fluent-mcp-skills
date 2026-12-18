"""Architecture-deepening contracts for the evidence seam (AR2) and gate seam (AR6).

Each test name carries its plan id (M5, M6, M16, M17, M18) so the delivery report can
map a machine check to the assertion that proves it.
"""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "packages" / "omp-fluent-mcp" / "src"
for path in (ROOT, ROOT / "scripts", SCRIPTS):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from check_architecture_contracts import check_guarded_run  # noqa: E402
from omp_platform.checks.init_run import init_run  # noqa: E402
from omp_platform.evidence_io import RunArtifactStore  # noqa: E402
from omp_platform.gate_evaluator import evaluate_run_gates  # noqa: E402
from omp_platform.guarded_run import GuardedFluentRun, RunLimits  # noqa: E402
from omp_platform.signoff import build_signoff  # noqa: E402


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def _artifact(run_dir: Path, rel_path: str) -> Path:
    return RunArtifactStore(run_dir).path_for(rel_path)


def _init_run(base: Path) -> Path:
    source = base / "source.cas.h5"
    source.write_bytes(b"read-only-case")
    run_dir = base / "run"
    init_run(
        run_dir,
        mode="audit",
        decision="architecture deepening evidence contract",
        inputs=[f"case={source}"],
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


def _set_gate(
    run_dir: Path,
    name: str,
    verdict: str,
    evidence: list[str],
    *,
    accepted_by: str | None = None,
    consequence: str | None = None,
) -> None:
    path = _artifact(run_dir, "gates.json")
    doc = json.loads(path.read_text(encoding="utf-8"))
    for entry in doc["gates"]:
        if entry["name"] == name:
            entry.update(
                {
                    "verdict": verdict,
                    "reason": "architecture deepening contract test",
                    "evidence": evidence,
                    "approver": "engineer:test" if verdict == "PASS" else None,
                    "approval_method": "operator-review" if verdict == "PASS" else None,
                    "accepted_by": accepted_by,
                    "consequence": consequence,
                }
            )
            if verdict == "FAIL-ACCEPTED":
                entry["signoff"] = build_signoff(
                    run_dir, entry, accepted_by=accepted_by, consequence=consequence
                )
            break
    else:
        raise AssertionError(f"gate {name} not declared")
    _write_json(path, doc)


def _baseline_preflight_bundle() -> dict:
    """The real defect shape: only physics_oracle fails, attributed to baseline_audit."""
    return {
        "observed_utc": "2026-12-13T00:00:00Z",
        "overall_status": "FAIL",
        "checks": {"physics_oracle": {"status": "FAIL"}},
        "blockers": [
            {
                "check": "physics_oracle",
                "code": "preflight.physics-oracle-failed",
                "message": "Physics oracle reported FAIL.",
                "gate": "baseline_audit",
            }
        ],
    }


class M5WriteSeamTests(unittest.TestCase):
    def test_M5_guarded_run_has_no_direct_artifact_writes(self) -> None:
        self.assertEqual(check_guarded_run(ROOT / "packages" / "omp-fluent-mcp" / "src" / "omp_platform" / "guarded_run.py"), [])


class M6RunArtifactStoreTests(unittest.TestCase):
    def test_M6_rejects_nonfinite_and_escaping_paths_without_residue(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            run_dir = root / "run"
            run_dir.mkdir()
            store = RunArtifactStore(run_dir)

            with self.assertRaises(ValueError):
                store.write_json("derived/evidence.json", {"value": float("nan")})
            self.assertFalse((run_dir / "derived" / "evidence.json").exists())

            with self.assertRaises(ValueError):
                store.write_json("../escape.json", {"value": 1})
            self.assertFalse((root / "escape.json").exists())

            self.assertEqual(list(root.rglob("*.tmp")), [])
            self.assertEqual([item for item in run_dir.rglob("*") if item.is_file()], [])

            written = store.write_json("derived/evidence.json", {"value": 1.5})
            self.assertEqual(json.loads(written.read_text(encoding="utf-8")), {"value": 1.5})
            self.assertEqual(list(root.rglob("*.tmp")), [])


class M16BaselinePreflightClaimTests(unittest.TestCase):
    def test_M16_baseline_audit_blocker_is_attributed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            run_dir = _init_run(Path(directory))
            _write_json(_artifact(run_dir, "derived/baseline.json"), {"zones": {}, "models": {}})
            _write_json(_artifact(run_dir, "derived/preflight_bundle.json"), _baseline_preflight_bundle())
            _set_gate(run_dir, "baseline_audit", "EVIDENCE-COMPLETE", ["derived/baseline.json"])

            code, report = _validate(run_dir)
            hits = [
                item
                for item in report["structural_problems"]
                if item["code"] == "preflight.blocker-unresolved"
            ]
            self.assertEqual(code, 2)
            self.assertEqual(len(hits), 1)
            self.assertIn("baseline_audit", hits[0]["message"])


class M17AcceptedPreflightClaimTests(unittest.TestCase):
    def test_M17_named_fail_accepted_clears_baseline_blocker(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            run_dir = _init_run(Path(directory))
            _write_json(_artifact(run_dir, "derived/baseline.json"), {"zones": {}, "models": {}})
            _write_json(_artifact(run_dir, "derived/preflight_bundle.json"), _baseline_preflight_bundle())
            _set_gate(
                run_dir,
                "baseline_audit",
                "FAIL-ACCEPTED",
                ["derived/baseline.json"],
                accepted_by="engineer:test",
                consequence="Oracle deviation accepted for this audit run.",
            )

            _code, report = _validate(run_dir)
            codes = {item["code"] for item in report["structural_problems"]}
            self.assertNotIn("preflight.blocker-unresolved", codes)


class _MockNode:
    def __init__(self, value):
        self._value = value

    def get_state(self):
        return self._value


class _MockZones:
    def __init__(self, names):
        self._names = list(names)

    def get_object_names(self):
        return list(self._names)


class _MockBatch:
    def get_field_data(self, request):
        zone = request.surfaces[0]
        if getattr(request, "field_name", None) == "y-plus":
            return {zone: np.array([45.0, 62.0, 88.0, 120.0])}
        return {zone: np.array([[1.5, 0.0, 0.0], [2.0, 0.0, 0.0], [2.5, 0.0, 0.0], [3.0, 0.0, 0.0]])}


class _ConvergedMockSolver:
    """A live-session stand-in that converges and conserves so both gates plan positive."""

    def __init__(self, run_dir: Path):
        self._run_dir = run_dir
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
                report=types.SimpleNamespace(fluxes=types.SimpleNamespace(mass_flow=self._write_flux))
            ),
        )
        self.fields = types.SimpleNamespace(
            field_data=types.SimpleNamespace(
                new_batch=lambda: _MockBatch(),
                get_field_data=lambda request: _MockBatch().get_field_data(request),
            ),
            reduction=types.SimpleNamespace(area=lambda locations: 9.0),
        )
        self.monitors = types.SimpleNamespace(
            get_monitor_set_data=lambda monitor_set_name: (
                [1, 2, 3],
                {"continuity": [5e-4, 4e-4, 3e-4], "x-velocity": [3e-5, 2.5e-5, 2.2e-5]},
            )
        )

    def _write_flux(self, zones, write_to_file, file_name):
        Path(file_name).write_text(
            "Mass Flow Rate (kg/s)\n"
            "  inlet_face         549.65305\n"
            "  outlet_face       -549.64915\n"
            "  Net                  0.00390\n",
            encoding="utf-8",
        )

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


class M18RuntimeGatePropagationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.source = self.base / "source.cas.h5"
        self.source.write_bytes(b"mock-case-content")
        self._orig_mod = sys.modules.get("ansys.fluent.core")
        sys.modules["ansys.fluent.core"] = _FAKE_FLUENT_CORE  # type: ignore[assignment]

    def tearDown(self) -> None:
        if self._orig_mod is None:
            sys.modules.pop("ansys.fluent.core", None)
        else:
            sys.modules["ansys.fluent.core"] = self._orig_mod
        self._tmp.cleanup()

    def test_M18_baseline_blocker_degrades_downstream_without_structural_conflict(self) -> None:
        run_dir = self.base / "run"
        # Synthetic inputs are confined to this temporary mock solver test.
        manifest = self.base / "mock-profile.json"
        manifest.write_text(json.dumps({
            "profile_id": "unit-test", "source": {"service_pack": 0, "product_version": "24.2.0"},
            "fingerprint": {"profile": "a" * 64}, "mutations_allowed": True,
            "verification": {"mock": "PASS"},
        }), encoding="utf-8")
        guarded = GuardedFluentRun(
            run_dir,
            profile_manifest=manifest,
            mode="resume",
            decision="M18 upstream preflight blocker propagation",
            inputs={"case": self.source},
            limits=RunLimits(),
            strict_validate=False,
            grantor="test-operator",
            grant_scope="write-approved",
        )
        with guarded:
            guarded.attach_solver(_ConvergedMockSolver(run_dir), owned=True)
            resource_path = _artifact(run_dir, "resource_status.json")
            resource = json.loads(resource_path.read_text(encoding="utf-8"))
            resource["licenses"] = [{"endpoint": "1055@localhost", "status": "checked_out", "active": True}]
            _write_json(resource_path, resource)
            _write_json(_artifact(run_dir, "derived/preflight_bundle.json"), {"overall_status": "PASS", "blockers": []})
            guarded.load_case_data(
                self.source,
                mesh_evidence={
                    "source": "unit-test mesh readback",
                    "min_orthogonal_quality": 0.8,
                    "boundary_layer": {"layers": 3, "first_layer_basis": "unit-test", "stair_step_locations": 0},
                },
            )
            guarded.iterate(3)
            guarded.audit_conservation()
            guarded.audit_wall_yplus()
            _write_json(_artifact(run_dir, "derived/preflight_bundle.json"), _baseline_preflight_bundle())

        gates = {
            entry["name"]: entry
            for entry in json.loads(_artifact(run_dir, "gates.json").read_text(encoding="utf-8"))["gates"]
        }
        self.assertEqual(gates["baseline_audit"]["verdict"], "FAIL")
        self.assertIn("Preflight blockers unresolved for baseline_audit", gates["baseline_audit"]["reason"])
        for name in ("convergence", "conservation"):
            self.assertEqual(gates[name]["verdict"], "UNKNOWN", name)
            self.assertIn("Blocked by upstream baseline_audit=FAIL", gates[name]["reason"])
        # Both downstream gates planned positive before the upstream downgrade.
        self.assertIn("Every monitored residual met", gates["convergence"]["reason"])
        self.assertIn("Mass imbalance", gates["conservation"]["reason"])
        # Delivery answers for every blocker, so it can never stay positive either.
        self.assertEqual(gates["delivery"]["verdict"], "FAIL")
        self.assertEqual(guarded._validation_result["structural_problem_count"], 0)

    def test_M18_gate_evaluator_preserves_named_fail_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            run_dir = _init_run(Path(directory))
            run_doc = json.loads(_artifact(run_dir, "run.json").read_text(encoding="utf-8"))
            run_doc["premises"]["iteration_or_time_step"] = True
            _write_json(_artifact(run_dir, "run.json"), run_doc)
            _write_json(_artifact(run_dir, "derived/baseline.json"), {"zones": {}})
            _write_json(_artifact(run_dir, "derived/convergence_check.json"), {"solve_outcome": "converged"})
            _write_json(_artifact(run_dir, "derived/series.json"), {"tail": []})
            _write_json(_artifact(run_dir, "derived/preflight_bundle.json"), _baseline_preflight_bundle())
            _set_gate(
                run_dir,
                "baseline_audit",
                "FAIL-ACCEPTED",
                ["derived/baseline.json"],
                accepted_by="engineer:test",
                consequence="Oracle deviation accepted for this audit run.",
            )
            plan = {
                "baseline_audit": {
                    "verdict": "EVIDENCE-COMPLETE",
                    "reason": "Baseline inventoried.",
                    "evidence": ["derived/baseline.json"],
                },
                "convergence": {
                    "verdict": "EVIDENCE-COMPLETE",
                    "reason": "Every monitored residual met the predeclared target.",
                    "evidence": ["derived/convergence_check.json", "derived/series.json"],
                },
            }
            entries = {
                entry["name"]: entry
                for entry in evaluate_run_gates(
                    plan, declared=["baseline_audit", "convergence"], run_dir=run_dir
                )
            }
            self.assertEqual(entries["baseline_audit"]["verdict"], "FAIL-ACCEPTED")
            self.assertEqual(entries["baseline_audit"]["accepted_by"], "engineer:test")
            self.assertEqual(
                entries["baseline_audit"]["consequence"],
                "Oracle deviation accepted for this audit run.",
            )
            self.assertEqual(entries["convergence"]["verdict"], "EVIDENCE-COMPLETE")


if __name__ == "__main__":
    unittest.main()
